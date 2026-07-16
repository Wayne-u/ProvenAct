$LocalModelLeaseFile = Join-Path $LogDir "local-model-leases.json"

function Get-LoopbackOllamaHost {
    param([Parameter(Mandatory = $true)][string]$Value)
    $uri = [Uri]$Value
    $address = $null
    $isLoopback = $uri.Host -ieq "localhost"
    if ([System.Net.IPAddress]::TryParse($uri.Host, [ref]$address)) {
        $isLoopback = [System.Net.IPAddress]::IsLoopback($address)
    }
    if (
        $uri.Scheme -notin @("http", "https") `
        -or -not $isLoopback `
        -or -not [string]::IsNullOrEmpty($uri.UserInfo)
    ) {
        throw "本地模型租约包含非 loopback Ollama 地址：$Value"
    }
    return $uri.GetLeftPart([System.UriPartial]::Authority)
}

function Get-RunningOllamaModels {
    param([Parameter(Mandatory = $true)][string]$HostUrl)
    try {
        $response = Invoke-RestMethod -Uri "$HostUrl/api/ps" -TimeoutSec 3
    }
    catch {
        $uri = [Uri]$HostUrl
        $listeners = @(Get-NetTCPConnection -LocalPort $uri.Port -State Listen -ErrorAction SilentlyContinue)
        if (-not $listeners.Count) { return @() }
        throw "Ollama 正在监听但无法读取模型状态：$($_.Exception.Message)"
    }
    return @($response.models | ForEach-Object {
        if ($_.name) { [string]$_.name }
        elseif ($_.model) { [string]$_.model }
    })
}

function Test-OllamaModelRunning {
    param(
        [Parameter(Mandatory = $true)][string]$Model,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$RunningModels
    )
    $candidates = @($Model)
    if (-not $Model.Contains(":")) { $candidates += "$Model`:latest" }
    return @($RunningModels | Where-Object { $_ -iin $candidates }).Count -gt 0
}

function Stop-LeasedOllamaModel {
    param(
        [Parameter(Mandatory = $true)][string]$HostUrl,
        [Parameter(Mandatory = $true)][string]$Model
    )
    $running = @(Get-RunningOllamaModels -HostUrl $HostUrl)
    if (-not (Test-OllamaModelRunning -Model $Model -RunningModels $running)) { return }
    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $ollama) { throw "无法卸载本地模型 $Model：未找到 ollama 命令。" }

    $previousHost = [Environment]::GetEnvironmentVariable("OLLAMA_HOST", "Process")
    try {
        $env:OLLAMA_HOST = $HostUrl
        & $ollama.Source stop $Model | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "ollama stop $Model 失败，退出码 $LASTEXITCODE。" }
    }
    finally {
        if ($null -eq $previousHost) { Remove-Item Env:OLLAMA_HOST -ErrorAction SilentlyContinue }
        else { $env:OLLAMA_HOST = $previousHost }
    }

    $deadline = (Get-Date).AddSeconds(10)
    do {
        $running = @(Get-RunningOllamaModels -HostUrl $HostUrl)
        if (-not (Test-OllamaModelRunning -Model $Model -RunningModels $running)) { return }
        Start-Sleep -Milliseconds 200
    } while ((Get-Date) -lt $deadline)
    throw "本地模型 $Model 在 10 秒内未释放。"
}

function Release-LocalModelLeases {
    param([string]$LeasePath = $LocalModelLeaseFile)
    if (-not (Test-Path -LiteralPath $LeasePath)) { return }
    $payload = Get-Content -LiteralPath $LeasePath -Raw | ConvertFrom-Json
    if ($payload.version -ne 1 -or $payload.models -isnot [System.Array]) {
        throw "本地模型租约文件格式无效：$LeasePath"
    }
    foreach ($lease in $payload.models) {
        $model = [string]$lease.model
        if ($model -notmatch '^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$') {
            throw "本地模型租约名称无效。"
        }
        $hostUrl = Get-LoopbackOllamaHost -Value ([string]$lease.host)
        Stop-LeasedOllamaModel -HostUrl $hostUrl -Model $model
    }
    Remove-Item -LiteralPath $LeasePath -Force
}
