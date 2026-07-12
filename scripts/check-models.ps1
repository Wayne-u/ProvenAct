$ErrorActionPreference = "Stop"

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Error "未找到 Ollama。请从 https://ollama.com/download 安装。"
    exit 1
}

$Required = @(
    "qwen3.5:4b",
    "qwen3.5:4b-rag",
    "qwen3-embedding:0.6b",
    "qwen3-embedding:0.6b-rag"
)
$Installed = ollama list
foreach ($Model in $Required) {
    if ($Installed -match [regex]::Escape($Model)) {
        Write-Host "[OK] $Model" -ForegroundColor Green
    }
    else {
        Write-Host "[缺少] $Model，运行：ollama pull $Model" -ForegroundColor Yellow
    }
}
