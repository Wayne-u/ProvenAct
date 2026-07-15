$Ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $Ollama) {
    throw "未找到 Ollama。"
}

$Root = Split-Path -Parent $PSScriptRoot
$env:OLLAMA_MODELS = Join-Path $Root "ollama_models"
$LogDir = Join-Path $Root "logs"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$RequiredModels = @("qwen3.5:4b", "qwen3-embedding:0.6b")
$RagChatModel = "qwen3.5:4b-rag"
$RagModelfile = Join-Path $PSScriptRoot "qwen3.5-rag.Modelfile"
$RagEmbeddingModel = "qwen3-embedding:0.6b-rag"
$EmbeddingModelfile = Join-Path $PSScriptRoot "qwen3-embedding-rag.Modelfile"
$InstalledModels = @()
try {
    $InstalledModels = (Invoke-RestMethod "http://127.0.0.1:11434/api/tags" -TimeoutSec 3).models.name
}
catch {}

if (@($RequiredModels | Where-Object { $_ -notin $InstalledModels }).Count -eq 0) {
    if ($RagChatModel -notin $InstalledModels) {
        & $Ollama.Source create $RagChatModel -f $RagModelfile
        if ($LASTEXITCODE -ne 0) { throw "创建 RAG 对话模型失败。" }
    }
    if ($RagEmbeddingModel -notin $InstalledModels) {
        & $Ollama.Source create $RagEmbeddingModel -f $EmbeddingModelfile
        if ($LASTEXITCODE -ne 0) { throw "创建 RAG Embedding 模型失败。" }
    }
} else {
    Get-Process | Where-Object { $_.ProcessName -in @("ollama", "ollama app") } | Stop-Process -Force
    Start-Sleep -Seconds 2
    Start-Process -FilePath $Ollama.Source -ArgumentList @("serve") -WorkingDirectory $Root `
        -WindowStyle Hidden -RedirectStandardOutput (Join-Path $LogDir "ollama.log") `
        -RedirectStandardError (Join-Path $LogDir "ollama.error.log")
    Start-Sleep -Seconds 4

    $InstalledModels = (Invoke-RestMethod "http://127.0.0.1:11434/api/tags" -TimeoutSec 10).models.name
    $Missing = @($RequiredModels | Where-Object { $_ -notin $InstalledModels })
    if ($Missing.Count) {
        throw "Ollama 缺少模型：$($Missing -join ', ')"
    }
    if ($RagChatModel -notin $InstalledModels) {
        & $Ollama.Source create $RagChatModel -f $RagModelfile
        if ($LASTEXITCODE -ne 0) { throw "创建 RAG 对话模型失败。" }
    }
    if ($RagEmbeddingModel -notin $InstalledModels) {
        & $Ollama.Source create $RagEmbeddingModel -f $EmbeddingModelfile
        if ($LASTEXITCODE -ne 0) { throw "创建 RAG Embedding 模型失败。" }
    }
}

foreach ($Model in @($RagChatModel, $RagEmbeddingModel)) {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/generate" -Method Post `
        -ContentType "application/json" `
        -Body (@{ model = $Model; keep_alive = 0; stream = $false } | ConvertTo-Json) `
        -TimeoutSec 15 | Out-Null
}
