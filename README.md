# ProvenAct

单用户、本地优先的项目 Agent 与 RAG 知识库。项目以本地文件夹为工作区，知识库作为可选的全局模块挂载；文档、索引、聊天记录和评测结果保存在本机。支持本地 Ollama 与 DeepSeek 等 OpenAI 兼容模型，不依赖 Docker。

## 功能

- 多知识库、资料文件夹、持久化对话与可追溯原文引用
- PDF、Office、Markdown、HTML、图片和常见源码导入
- Zotero 文献库与 PDF 附件增量同步
- 类型感知父子索引：章节、表格、代码符号和页码/行号定位
- Docling OCR 与复杂版面解析；可提取文字的 PDF 使用低内存结构化路径
- LanceDB Vector + FTS、RRF、多查询与 Qwen3 Reranker
- `@项目/...` 与 `@知识库/...` 使用结构化引用限定当前轮关注范围
- 本地/远程模型切换、Thinking 强度控制和系统凭据库 API Key
- 项目工作区 Agent：检查、搜索、读取、精确补丁、diff 与 PowerShell 7；外部路径和高风险命令按策略审批
- 检索调试及 Recall、MRR、nDCG 等评测

## 环境要求

- Windows 10/11
- Python 3.12+
- Node.js 22.12+（CLI 使用 Ink 7）
- [Ollama](https://ollama.com/download)（仅使用本地模型时需要）

首次安装会下载 Python 与前端依赖，耗时取决于网络速度。本地模型不会自动安装或启动。

## 首次安装

在项目根目录打开 PowerShell：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup.ps1
```

需要同时安装默认 Ollama 模型时：

```powershell
.\scripts\setup.ps1 -InstallModels
```

## 启动方式

### 开发模式

一条命令同时启动后端和前端开发服务器：

```powershell
.\scripts\dev.ps1
```

脚本会先停止本项目遗留的前后端进程，再以单实例后台启动，不要求 Ollama 正在运行。访问 `http://127.0.0.1:5173`；日志和 PID 都保存在 `logs` 目录。

### 生产模式

```powershell
.\scripts\start.ps1
```

脚本会先停止开发服务、执行前端生产构建，再以单实例后台运行 FastAPI。访问 `http://127.0.0.1:8000`。

### CLI

首次安装后可直接进入共享同一后端、项目和对话的终端 Agent：

```powershell
provenact auth login
provenact
```

无头调用支持流式文本、NDJSON、stdin、附件和结构化引用：

```powershell
provenact ask "概括当前项目"
Get-Content .\prompt.md | provenact ask --quiet
provenact ask "检查报告" --file .\report.pdf --ref src --json
```

CLI 默认使用暖色品牌主题、终端原生滚屏和折叠工具摘要；危险命令会在终端内明确审批。完整安装、快捷键、管理命令和退出码见 [CLI 使用文档](docs/cli.md)。

## 停止和重启

统一停止前后端及其 reload 子进程：

```powershell
.\scripts\stop.ps1
```

重新运行 `dev.ps1` 或 `start.ps1` 会先清理同端口旧实例，不会复用已经加载旧代码的后端。

检查端口占用：

```powershell
Get-NetTCPConnection -LocalPort 8000,5173 -State Listen -ErrorAction SilentlyContinue |
  Select-Object LocalPort, OwningProcess
```

日志位于 `logs/`，常用文件包括 `backend.log`、`backend.error.log`、`frontend-dev.log` 和 `ollama.error.log`。

## 本地模型与上下文

- 对话：本地 Chat 默认禁用；启用时按模型 Profile 配置上下文窗口，与 API 模型使用同一工作流
- Embedding：`qwen3-embedding:0.6b-rag`，1024 维，2048 上下文，默认禁用
- Reranker：`Qwen/Qwen3-Reranker-0.6B`，仅在启用 RAG 后加载

内置的 Ollama Chat 和 Embedding 配置都默认禁用，RAG 也默认关闭。可在“模型设置”中启停当前进程的 RAG；`RAG_AUTO_START=true` 可改为随服务启动。默认启动不会探测 Ollama，未安装 Ollama 也不影响远程模型聊天、项目和工作区工具。禁用的对话模型不会出现在聊天模型列表中。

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

启用 RAG 后 Embedding 和 Reranker 会预热并常驻；关闭 RAG 会卸载二者。`RAG_RERANKER_IDLE_TIMEOUT_SECONDS=0` 表示启用期间不按空闲时间卸载。本地生成模型不会触发 Reranker 卸载；启用本地 Chat 前应确认显存与系统提交额度足够。Windows 建议启用系统管理的页文件；修改页文件后需要重启系统才会生效。

## Zotero

在知识库“资料”页点击“同步 Zotero”，先选择要同步的 collection。同步期间需保持 Zotero Desktop 运行，并在 Zotero 设置中启用本地 API。

Zotero 按所选 collection 手动增量同步；内容未变化时不会重新解析或重建索引。

每份资料有一个主文件夹，并可附加多个标签。目录同步会保留相对层级并在应用前展示新增、更新、改名和删除差异。项目可同时挂载多个全局知识库；聊天输入 `@` 可选择项目目录、整个知识库或知识库文件夹，该范围只作用于当前轮。

## 上下文预算

模型的能力窗口默认记录为 200K，但检索不会填满窗口：事实、标准和复杂问题的证据预算默认上限分别为 12K、32K 和 64K。Ollama 仅在用户手动选择时使用，不会在远程模型失败时自动切换。

智能聊天不运行固定前置 RAG 或知识库查询规划器：普通消息由模型判断是否调用知识工具，普通闲聊和基于上文的改写可以直接回答；显式引用知识库或知识库文件夹时首轮必须调用知识工具。

同一 Context Epoch 内的模型消息只追加，工具 Schema 保持固定。大型工具结果第一次进入模型前确定稳定投影，超出上限的完整内容写入可校验 Artifact。只有 L3 Generation 压缩会降低可见输入：默认在实际输入预算仅剩 20K 时触发，压缩后不超过输入预算的 30% 与 48K 中的较低值；放不进硬上限的最近完整工具组会并入本次语义摘要。同一 Run 可继续执行并产生多个 Epoch。长期目标、约束、决策、进度和精确事实由 L3 state、rollup 与 facts 共同维护，不另行周期调用 Session Memory 或 Handoff。

项目根目录可放置精确命名的 `AGENTS.md`，作为该项目的代码、架构、测试和工作流约束。每个 Run 创建时会固定一份内容快照，后续恢复和 L3 压缩继续使用同一版本；嵌套目录、其他大小写或单数文件名不会被自动加载。文件必须是普通 UTF-8 文本且不超过 32 KiB。

## OpenCode Go

在“模型设置”中选择 `OpenCode Go`，填写订阅 API Key，并从模型建议中选择 GLM、Kimi、DeepSeek 或 MiMo 的 OpenAI Chat Completions 兼容型号。Base URL 固定为：

```text
https://opencode.ai/zen/go/v1
```

当前应用接入 `/chat/completions` 接口；使用 Anthropic `/messages` 的 MiniMax M3、Qwen3.7 等型号不在此入口中。可用模型列表以 OpenCode Go 官方页面为准。

## 数据目录

运行数据保存在 `data/`：

- `metadata.db`：项目、知识库、对话、运行、模型配置和评测元数据
- `lance/`：向量及全文索引
- `uploads/`：原始资料
- `artifacts/`：Docling 结构化解析结果

应用启动时会校验 `metadata.db` 是否符合当前结构；全新数据库直接建立当前结构，已处于上一受支持版本的数据库只追加当前基线标记，不再重复执行历史迁移。升级前仍应备份 `metadata.db`，过旧或结构不完整的数据库会明确拒绝启动。

`data/` 已加入 `.gitignore`。资料和文件夹删除后进入回收站，保留 30 天后由后台任务清理文件和索引。

Hugging Face、Docling 和 PyTorch 模型缓存保存在项目内的 `model_cache/`，Ollama 模型保存在 `ollama_models/`；两者均不会写入 Git。

## 测试与构建

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests
.\.venv\Scripts\python.exe -m pytest backend\tests\e2e
.\.venv\Scripts\python.exe -m pytest backend\tests\platform
cd frontend
npm test
npm run build
cd ..\cli
npm test
npm run typecheck
npm run lint
npm run lint:dead-code
npm run build
```

`backend/tests/e2e/` 保留完整跨层业务流程，`backend/tests/platform/` 保留真实 PowerShell 与进程树集成；其余测试按业务模块运行。提交前仍执行完整 `backend/tests`，分层目录用于本地定向回归。

生产环境关闭了 `/docs`。主要 API 均位于 `/api/` 下。

## 当前边界

当前为单用户本地部署，包含登录、智能聊天和知识库检索，但不包含多租户、云盘连接器、音视频处理、目录实时监听或整站爬取。普通 Chat 的代码工具访问外部绝对路径，以及 `shell` 的外部 `cwd`、静态路径参数，均按读取/写入路径请求“仅本次”或“当前聊天”审批；聊天授权随权限策略哈希变化失效。`shell` 固定使用 PowerShell 7，只支持前台、非交互命令；它提供命令与显式路径的策略边界，但不构成操作系统级沙箱，无法约束脚本内部未在命令中声明的文件访问。Embedding 模型维度与知识库索引绑定；更换 Embedding 模型时应新建知识库并重新导入资料。
