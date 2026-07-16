param(
    [string]$ApiBaseUrl = "http://127.0.0.1:11434"
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "service-common.ps1")
. (Join-Path $PSScriptRoot "ollama-models.ps1")
$Ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $Ollama) {
    throw "未找到 Ollama。"
}

$ApiBaseUrl = Get-LoopbackOllamaHost -Value $ApiBaseUrl
$RequiredModels = @("qwen3.5:4b", "qwen3-embedding:0.6b")
$RagChatModel = "qwen3.5:4b-rag"
$RagEmbeddingModel = "qwen3-embedding:0.6b-rag"

try {
    $InstalledModels = @(
        (Invoke-RestMethod "$ApiBaseUrl/api/tags" -TimeoutSec 3).models |
            ForEach-Object { [string]$_.name }
    )
}
catch {
    throw "Ollama daemon 不可用，请先启动正确的本地实例：$($_.Exception.Message)"
}

$Missing = @($RequiredModels | Where-Object { $_ -notin $InstalledModels })
if ($Missing.Count) {
    throw "Ollama 缺少基础模型：$($Missing -join ', ')。请先在当前 daemon 中安装。"
}

$PreviousHost = [Environment]::GetEnvironmentVariable("OLLAMA_HOST", "Process")
try {
    $env:OLLAMA_HOST = $ApiBaseUrl
    if ($RagChatModel -notin $InstalledModels) {
        & $Ollama.Source create $RagChatModel -f (Join-Path $PSScriptRoot "qwen3.5-rag.Modelfile")
        if ($LASTEXITCODE -ne 0) { throw "创建 RAG 对话模型失败。" }
    }
    if ($RagEmbeddingModel -notin $InstalledModels) {
        & $Ollama.Source create $RagEmbeddingModel -f (Join-Path $PSScriptRoot "qwen3-embedding-rag.Modelfile")
        if ($LASTEXITCODE -ne 0) { throw "创建 RAG Embedding 模型失败。" }
    }
}
finally {
    if ($null -eq $PreviousHost) { Remove-Item Env:OLLAMA_HOST -ErrorAction SilentlyContinue }
    else { $env:OLLAMA_HOST = $PreviousHost }
}

foreach ($Model in @($RagChatModel, $RagEmbeddingModel)) {
    Invoke-RestMethod -Uri "$ApiBaseUrl/api/generate" -Method Post `
        -ContentType "application/json" `
        -Body (@{ model = $Model; keep_alive = 0; stream = $false } | ConvertTo-Json) `
        -TimeoutSec 15 | Out-Null
}
