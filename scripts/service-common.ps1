$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$LogDir = Join-Path $Root "logs"
$ModelCacheDir = Join-Path $Root "model_cache"
$env:HF_HOME = Join-Path $ModelCacheDir "huggingface"
$env:TORCH_HOME = Join-Path $ModelCacheDir "torch"
$env:DOCLING_CACHE_DIR = Join-Path $ModelCacheDir "docling"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $Utf8NoBom
[Console]::OutputEncoding = $Utf8NoBom
$OutputEncoding = $Utf8NoBom

function Get-ManagedProcessFile {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [string]$MetadataDirectory = $LogDir
    )
    return Join-Path $MetadataDirectory "$Name.pid"
}

function Get-StringSha256 {
    param([Parameter(Mandatory = $true)][string]$Value)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Value)
        return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $sha.Dispose()
    }
}

function Get-ProcessCreationFiletime {
    param([Parameter(Mandatory = $true)]$Process)
    return $Process.StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
}

function Get-ProcessIdentity {
    param([Parameter(Mandatory = $true)][int]$ProcessId)
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if (-not $cim) { return $null }
    $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $process) { return $null }
    return [pscustomobject]@{
        pid = $ProcessId
        creation_filetime = Get-ProcessCreationFiletime -Process $process
        executable = [System.IO.Path]::GetFullPath([string]$cim.ExecutablePath)
        command_sha256 = Get-StringSha256 ([string]$cim.CommandLine)
    }
}

function Read-ManagedProcessMetadata {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ExpectedService
    )
    $metadata = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    $valid = $metadata.version -eq 1 `
        -and $metadata.service -ceq $ExpectedService `
        -and [int64]$metadata.pid -gt 0 `
        -and [string]$metadata.creation_filetime -match '^\d+$' `
        -and -not [string]::IsNullOrWhiteSpace([string]$metadata.executable) `
        -and [string]$metadata.command_sha256 -match '^[a-f0-9]{64}$'
    if (-not $valid) {
        throw "托管进程元数据无效：$Path"
    }
    return $metadata
}

function Assert-ManagedProcessIdentity {
    param(
        [Parameter(Mandatory = $true)]$Metadata,
        [Parameter(Mandatory = $true)]$Identity
    )
    $sameExecutable = [StringComparer]::OrdinalIgnoreCase.Equals(
        [System.IO.Path]::GetFullPath([string]$Metadata.executable),
        [string]$Identity.executable
    )
    if (
        [string]$Metadata.creation_filetime -cne [string]$Identity.creation_filetime `
        -or -not $sameExecutable `
        -or [string]$Metadata.command_sha256 -cne [string]$Identity.command_sha256
    ) {
        throw "PID $($Metadata.pid) 已不属于托管服务 $($Metadata.service)，拒绝终止。"
    }
}

function Write-ManagedProcessMetadata {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [string]$MetadataDirectory = $LogDir
    )
    $identity = $null
    $deadline = (Get-Date).AddSeconds(2)
    while (-not $identity -and (Get-Date) -lt $deadline) {
        $identity = Get-ProcessIdentity -ProcessId $ProcessId
        if (-not $identity) { Start-Sleep -Milliseconds 50 }
    }
    if (-not $identity) { throw "无法读取 $Name 进程身份。" }
    New-Item -ItemType Directory -Path $MetadataDirectory -Force | Out-Null
    $path = Get-ManagedProcessFile -Name $Name -MetadataDirectory $MetadataDirectory
    $temporary = "$path.$PID.tmp"
    @{
        version = 1
        service = $Name
        pid = $identity.pid
        creation_filetime = $identity.creation_filetime
        executable = $identity.executable
        command_sha256 = $identity.command_sha256
    } | ConvertTo-Json | Set-Content -LiteralPath $temporary -Encoding UTF8
    Move-Item -LiteralPath $temporary -Destination $path -Force
}

function Get-ProcessTreeIds {
    param(
        [Parameter(Mandatory = $true)][int]$RootProcessId,
        [Parameter(Mandatory = $true)][object[]]$Processes
    )
    $pending = [System.Collections.Generic.Queue[int]]::new()
    $pending.Enqueue($RootProcessId)
    $tree = [System.Collections.Generic.List[int]]::new()
    while ($pending.Count -gt 0) {
        $current = $pending.Dequeue()
        if ($tree.Contains($current)) { continue }
        $tree.Add($current)
        foreach ($child in $Processes | Where-Object { $_.ParentProcessId -eq $current }) {
            $pending.Enqueue([int]$child.ProcessId)
        }
    }
    return $tree.ToArray()
}

function Stop-ProcessTree {
    param(
        [Parameter(Mandatory = $true)][int]$RootProcessId,
        [string]$ExpectedRootCreationFiletime
    )
    $tracked = @{}
    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $deadline) {
        $snapshot = @(Get-CimInstance Win32_Process)
        $rootIdentity = Get-ProcessIdentity -ProcessId $RootProcessId
        $rootReused = $rootIdentity `
            -and $ExpectedRootCreationFiletime `
            -and [string]$rootIdentity.creation_filetime -cne $ExpectedRootCreationFiletime
        if ($rootReused -and -not $tracked.Count) {
            throw "PID $RootProcessId 已被复用，拒绝终止新进程。"
        }
        $treeIds = if ($rootIdentity -and -not $rootReused) {
            @(Get-ProcessTreeIds -RootProcessId $RootProcessId -Processes $snapshot)
        }
        else {
            @()
        }
        foreach ($processId in $treeIds) {
            $identity = Get-ProcessIdentity -ProcessId $processId
            if (
                $processId -eq $RootProcessId `
                -and $identity `
                -and $ExpectedRootCreationFiletime `
                -and [string]$identity.creation_filetime -cne $ExpectedRootCreationFiletime
            ) {
                continue
            }
            if ($identity -and -not $tracked.ContainsKey($processId)) {
                $tracked[$processId] = [string]$identity.creation_filetime
            }
        }

        $survivors = @()
        foreach ($processId in @($RootProcessId) + @($tracked.Keys | Where-Object { $_ -ne $RootProcessId })) {
            $target = Get-Process -Id $processId -ErrorAction SilentlyContinue
            if (-not $target) { continue }
            $creationFiletime = Get-ProcessCreationFiletime -Process $target
            if ($creationFiletime -cne $tracked[$processId]) { continue }
            try {
                Stop-Process -InputObject $target -Force -ErrorAction Stop
            }
            catch {
                $remaining = Get-ProcessIdentity -ProcessId $processId
                if ($remaining -and [string]$remaining.creation_filetime -ceq $tracked[$processId]) {
                    throw
                }
            }
            $survivors += $processId
        }
        if (-not $survivors.Count) { return }
        Start-Sleep -Milliseconds 100
    }

    $remainingIds = @($tracked.Keys | Where-Object {
        $identity = Get-ProcessIdentity -ProcessId $_
        $identity -and [string]$identity.creation_filetime -ceq $tracked[$_]
    })
    if ($remainingIds.Count) {
        throw "进程树未完全停止：$($remainingIds -join ', ')"
    }
}

function Stop-ManagedProcess {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [string]$MetadataDirectory = $LogDir
    )
    $path = Get-ManagedProcessFile -Name $Name -MetadataDirectory $MetadataDirectory
    if (-not (Test-Path -LiteralPath $path)) { return }
    $metadata = Read-ManagedProcessMetadata -Path $path -ExpectedService $Name
    $identity = Get-ProcessIdentity -ProcessId ([int]$metadata.pid)
    if (-not $identity) {
        Remove-Item -LiteralPath $path -Force
        return
    }
    Assert-ManagedProcessIdentity -Metadata $metadata -Identity $identity
    Stop-ProcessTree `
        -RootProcessId ([int]$metadata.pid) `
        -ExpectedRootCreationFiletime ([string]$metadata.creation_filetime)
    $remaining = Get-ProcessIdentity -ProcessId ([int]$metadata.pid)
    if ($remaining -and [string]$remaining.creation_filetime -ceq [string]$metadata.creation_filetime) {
        throw "$Name 进程未停止。"
    }
    Remove-Item -LiteralPath $path -Force
}

function Assert-PortAvailable {
    param([Parameter(Mandatory = $true)][int]$Port)
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($listeners.Count) {
        $owners = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
        throw "端口 $Port 被非本次启动流程占用（PID: $($owners -join ', ')），未终止该进程。"
    }
}

function Find-ExpectedPortProcessRoot {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][int]$Port
    )
    if ($ArgumentList | Where-Object { $_ -match '[\s"]' }) { return $null }
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if (-not $listeners.Count) { return $null }
    $expectedExecutable = [System.IO.Path]::GetFullPath($FilePath)
    $expectedCommandLine = "`"$expectedExecutable`" $($ArgumentList -join ' ')"
    $expectedCommandHash = Get-StringSha256 $expectedCommandLine
    $processes = @(Get-CimInstance Win32_Process)
    $byId = @{}
    foreach ($process in $processes) {
        $byId[[int]$process.ProcessId] = $process
    }
    $roots = [System.Collections.Generic.HashSet[int]]::new()
    foreach ($ownerId in @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)) {
        $cursorId = [int]$ownerId
        $visited = [System.Collections.Generic.HashSet[int]]::new()
        $matchedRoot = $null
        while ($cursorId -gt 0 -and $visited.Add($cursorId)) {
            $candidate = $byId[$cursorId]
            if (-not $candidate) { break }
            $identity = Get-ProcessIdentity -ProcessId $cursorId
            if ($identity) {
                $sameExecutable = [StringComparer]::OrdinalIgnoreCase.Equals(
                    $expectedExecutable,
                    [string]$identity.executable
                )
                if (
                    $sameExecutable `
                    -and [string]$identity.command_sha256 -ceq $expectedCommandHash
                ) {
                    $matchedRoot = $identity
                    break
                }
            }
            $cursorId = [int]$candidate.ParentProcessId
        }
        if (-not $matchedRoot) { return $null }
        [void]$roots.Add([int]$matchedRoot.pid)
    }
    if ($roots.Count -ne 1) { return $null }
    $rootId = [int]@($roots)[0]
    $treeIds = @(Get-ProcessTreeIds -RootProcessId $rootId -Processes $processes)
    if ($listeners | Where-Object { $_.OwningProcess -notin $treeIds }) { return $null }
    return Get-ProcessIdentity -ProcessId $rootId
}

function Stop-ExpectedPortProcess {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][int]$Port
    )
    $root = Find-ExpectedPortProcessRoot `
        -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -Port $Port
    if (-not $root) { return $false }
    Stop-ProcessTree `
        -RootProcessId ([int]$root.pid) `
        -ExpectedRootCreationFiletime ([string]$root.creation_filetime)
    return $true
}

function Stop-StaleLocalBackend {
    $variants = @(
        [pscustomobject]@{
            arguments = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000")
        },
        [pscustomobject]@{
            arguments = @("-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000")
        },
        [pscustomobject]@{
            arguments = @(
                "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1",
                "--port", "8000",
                "--proxy-headers",
                "--forwarded-allow-ips", "127.0.0.1"
            )
        }
    )
    foreach ($variant in $variants) {
        $stopped = Stop-ExpectedPortProcess `
            -FilePath $Python `
            -ArgumentList ([string[]]$variant.arguments) `
            -Port 8000
        if ($stopped) { return }
    }
}

function Start-ManagedProcess {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [string]$MetadataDirectory = $LogDir
    )
    New-Item -ItemType Directory -Path $MetadataDirectory -Force | Out-Null
    Stop-ManagedProcess -Name $Name -MetadataDirectory $MetadataDirectory
    $process = Start-Process -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -WorkingDirectory $WorkingDirectory `
        -WindowStyle Hidden `
        -PassThru `
        -RedirectStandardOutput (Join-Path $MetadataDirectory "$Name.log") `
        -RedirectStandardError (Join-Path $MetadataDirectory "$Name.error.log")
    $creationFiletime = $null
    try {
        $creationFiletime = Get-ProcessCreationFiletime -Process $process
        Write-ManagedProcessMetadata -Name $Name -ProcessId $process.Id -MetadataDirectory $MetadataDirectory
    }
    catch {
        $launchError = $_
        if ($creationFiletime) {
            Stop-ProcessTree `
                -RootProcessId $process.Id `
                -ExpectedRootCreationFiletime $creationFiletime
        }
        throw $launchError
    }
    return $process
}

function Invoke-CleanupSteps {
    param([Parameter(Mandatory = $true)][object[]]$Steps)
    $errors = [System.Collections.Generic.List[string]]::new()
    foreach ($step in $Steps) {
        try { & $step.Action }
        catch { [void]$errors.Add("$($step.Label): $($_.Exception.Message)") }
    }
    if ($errors.Count) {
        throw "清理未完整完成：`n$($errors -join "`n")"
    }
}

function Start-ManagedService {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][int]$Port,
        [string]$MetadataDirectory = $LogDir,
        [int]$StartupTimeoutSeconds = 15
    )
    Stop-ManagedProcess -Name $Name -MetadataDirectory $MetadataDirectory
    $null = Stop-ExpectedPortProcess `
        -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -Port $Port
    Assert-PortAvailable -Port $Port
    $process = Start-ManagedProcess `
        -Name $Name `
        -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -WorkingDirectory $WorkingDirectory `
        -MetadataDirectory $MetadataDirectory
    $deadline = (Get-Date).AddSeconds($StartupTimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 300
        $process.Refresh()
        if ($process.HasExited) {
            Stop-ManagedProcess -Name $Name -MetadataDirectory $MetadataDirectory
            throw "$Name 进程提前退出，请检查 logs\$Name.error.log。"
        }
        $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
        if (-not $listeners.Count) { continue }
        $tree = @(Get-ProcessTreeIds -RootProcessId $process.Id -Processes @(Get-CimInstance Win32_Process))
        $unexpected = @($listeners | Where-Object { $_.OwningProcess -notin $tree })
        if ($unexpected.Count) {
            Stop-ManagedProcess -Name $Name -MetadataDirectory $MetadataDirectory
            throw "端口 $Port 在启动期间被其他进程占用。"
        }
        return $process
    }
    Stop-ManagedProcess -Name $Name -MetadataDirectory $MetadataDirectory
    throw "$Name 未能在 $StartupTimeoutSeconds 秒内监听端口 $Port，请检查 logs\$Name.error.log。"
}
