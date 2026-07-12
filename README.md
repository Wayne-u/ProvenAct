# Local RAG

单用户、本地优先的 RAG 知识库。文档、索引、聊天记录和评测结果保存在本机；支持本地 Ollama 与 DeepSeek 等 OpenAI 兼容模型，不依赖 Docker。

## 功能

- 多知识库、持久化对话与可追溯原文引用
- PDF、Office、Markdown、HTML、图片和常见源码导入
- Zotero 文献库与 PDF 附件增量同步
- Docling OCR、版面/表格解析和结构化切分
- LanceDB 向量检索、Jieba/BM25、RRF 与 Qwen3 Reranker
- 本地/远程模型切换、Thinking 强度控制和系统凭据库 API Key
- 研究 Agent：计划、检索、深读、执行记录与 Markdown 报告
- 检索调试及 Recall、MRR、nDCG 等评测

## 环境要求

- Windows 10/11
- Python 3.12+
- Node.js 20+
- [Ollama](https://ollama.com/download)

首次安装会下载 Python 依赖、Docling 组件和本地模型，耗时取决于网络速度。

## 首次安装

在项目根目录打开 PowerShell：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup.ps1
```

已有兼容模型服务、不需要下载 Ollama 模型时：

```powershell
.\scripts\setup.ps1 -SkipModels
```

## 启动方式

### 开发模式

一条命令同时启动后端和前端开发服务器：

```powershell
.\scripts\dev.ps1
```

访问 `http://localhost:5173`。Vite 会热更新前端，Uvicorn 会在 Python 文件变化后自动重载后端。
如果 8000 端口已有健康的 Local RAG 后端，`dev.ps1` 会复用它并继续启动前端。

也可以用两个 PowerShell 窗口分别启动，便于独立观察和重启：

窗口一——后端：

```powershell
cd D:\my-rag\backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

窗口二——前端：

```powershell
cd D:\my-rag\frontend
npm run dev
```

### 生产模式

```powershell
.\scripts\start.ps1
```

脚本会先执行前端生产构建，再由 FastAPI 同时提供 API 和前端页面。访问 `http://127.0.0.1:8000`。

## 停止和重启

### 开发模式分别重启

- 后端：在后端窗口按 `Ctrl+C`，重新执行后端启动命令。使用 `--reload` 时，普通 Python 代码修改无需手动重启；新增路由或进程异常时建议重启。
- 前端：在前端窗口按 `Ctrl+C`，重新执行 `npm run dev`。普通 React/CSS 修改通常由 Vite 热更新，无需重启。
- 同时运行 `dev.ps1` 时：在该窗口按 `Ctrl+C`，再重新运行 `.\scripts\dev.ps1`。

### 生产模式重启

在运行 `start.ps1` 的窗口按 `Ctrl+C`，然后重新执行：

```powershell
.\scripts\start.ps1
```

生产模式必须重新运行该脚本，前端的新构建和后端的新代码才会一起生效。不要在旧的 8000 端口进程仍运行时重复启动。

检查端口占用：

```powershell
Get-NetTCPConnection -LocalPort 8000,5173 -State Listen -ErrorAction SilentlyContinue |
  Select-Object LocalPort, OwningProcess
```

日志位于 `logs/`，常用文件包括 `backend.log`、`backend.error.log`、`frontend-dev.log` 和 `ollama.error.log`。

## 本地模型与上下文

- 对话：`qwen3.5:4b-rag`，共享 `qwen3.5:4b` 权重，当前上下文为 12000
- Embedding：`qwen3-embedding:0.6b`，1024 维
- Reranker：`Qwen/Qwen3-Reranker-0.6B`，首次检索时下载

RAG 模型配置位于 `scripts/qwen3.5-rag.Modelfile`。修改 `num_ctx` 后需要重新创建模型并停止旧实例：

```powershell
ollama create qwen3.5:4b-rag -f .\scripts\qwen3.5-rag.Modelfile
ollama stop qwen3.5:4b-rag
```

下一次对话会按新上下文重新加载模型。检查实际加载值：

```powershell
ollama ps
.\scripts\check-models.ps1
```

8GB 显存默认让 Reranker 在 CPU 运行，避免与 Ollama 争抢显存。可在 `.env` 中通过 `RAG_RERANKER_DEVICE` 调整。

## Zotero

在知识库“资料”页点击“一键导入 / 更新”。同步期间需保持 Zotero Desktop 运行，并在 Zotero 设置中启用本地 API。

## OpenCode Go

在“模型设置”中选择 `OpenCode Go`，填写订阅 API Key，并从模型建议中选择 GLM、Kimi、DeepSeek 或 MiMo 的 OpenAI Chat Completions 兼容型号。Base URL 固定为：

```text
https://opencode.ai/zen/go/v1
```

当前应用接入 `/chat/completions` 接口；使用 Anthropic `/messages` 的 MiniMax M3、Qwen3.7 等型号不在此入口中。可用模型列表以 OpenCode Go 官方页面为准。

## 数据目录

运行数据保存在 `data/`：

- `metadata.db`：知识库、任务、对话、模型配置和评测元数据
- `lance/`：向量及全文索引
- `uploads/`：原始资料
- `artifacts/`：Docling 结构化解析结果

`data/` 已加入 `.gitignore`。删除知识库或资料时，对应文件和索引会一并清理。

## 测试与构建

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests
cd frontend
npm test
npm run build
```

生产环境关闭了 `/docs`。主要 API 均位于 `/api/` 下。

## 当前边界

当前为单用户本地部署，包含登录与研究 Agent，但不包含多租户、云盘连接器、音视频处理、目录实时监听或整站爬取。Embedding 模型维度与知识库索引绑定；更换 Embedding 模型时应新建知识库并重新导入资料。
