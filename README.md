# ProvenAct

ProvenAct 是一个本地优先的项目 Agent 工作台。它以本地文件夹作为项目边界，把项目对话、代码阅读与修改、命令执行、后台任务、模型配置和可选知识库放在同一个工作流中。

ProvenAct 适合用来：

- 理解和维护本地代码库
- 运行测试、分析结果并提交精确修改
- 管理长期项目对话、计划和后台任务
- 将文档、研究资料和项目文件交给模型进行有依据的问答
- 在 Web 界面与终端 CLI 之间共享同一套项目、对话和运行记录

项目当前面向 Windows 10/11 的单用户本地部署。默认数据保存在本机，不要求 Docker；知识库和本地模型都是可选能力。

## 目录

- [核心能力](#核心能力)
- [总体架构](#总体架构)
- [技术栈](#技术栈)
- [安装与部署](#安装与部署)
- [配置](#配置)
- [数据与备份](#数据与备份)
- [代码结构](#代码结构)
- [测试与构建](#测试与构建)
- [当前边界](#当前边界)
- [设计文档](#设计文档)

## 核心能力

### 项目 Agent

- 选择本地文件夹创建项目，项目拥有独立的对话、配置、Skills 和后台任务。
- 通过 <code>find_files</code>、代码搜索、文件读取、图片查看和 Git 读取工具理解工作区。
- 使用精确文本替换修改文件，带 SHA-256 版本校验，避免覆盖外部编辑造成的变更。
- 使用 PowerShell 7 执行测试、构建和其他项目命令；长时间命令可以作为可观察、可取消的任务运行。
- 支持 Build/Default 与只读 Plan 模式，支持运行取消、重启、分叉、检查点和工作区回退。
- 通过项目根目录的 <code>AGENTS.md</code> 声明代码、架构、测试和工作流约束；每次运行会固定一份内容快照。

### 模型与网络

- 通过模型设置管理对话模型和 Embedding 模型，可在本地 Ollama 与远程服务之间切换。
- 内置 DeepSeek、OpenCode Go、Ollama 适配器，并支持 OpenAI、SiliconFlow 和其他 OpenAI 兼容接口。
- 支持 Thinking 强度、视觉输入、模型连通性测试和系统凭据库中的 API Key。
- 可按项目启用联网能力，支持 Tavily 或 Brave 搜索，以及受策略限制的网页抓取。

### 可选知识库

知识库是独立的全局资料模块，可以挂载到一个或多个项目；不使用知识库时，普通项目 Agent 不需要启动检索运行时。

- 导入 PDF、Office、Markdown、HTML、文本、代码和常见图片格式；扫描 PDF 和图片可使用 OCR。
- 从文件夹、网页或 Zotero collection 导入资料，并保留版本、目录、标签和原文定位。
- 使用向量检索与全文检索融合、RRF、多查询、重排和父级上下文扩展。
- 回答附带页码、章节或行号引用；检索调试页可分别查看候选召回与实际进入模型的证据。
- 支持 Recall、MRR、nDCG 等检索评测，用于检查资料解析、召回和排序质量。
- 在对话中使用 <code>@项目/...</code>、<code>@知识库/...</code> 或知识库文件夹引用，限定当前轮的工作范围。

## 总体架构

~~~mermaid
flowchart TB
    Web["Web UI<br/>React + Vite"]
    CLI["CLI<br/>Node.js + Ink"]
    API["FastAPI API<br/>Auth · Chat · Projects · Tasks"]
    Feature["Feature Modules<br/>Models · Network · Knowledge · Tools · Skills"]
    Runtime["Agent Runtime<br/>Run Supervisor · Context · Tool Loop<br/>Policy · Approval · Workspace · Shell"]
    Store["Persistence<br/>SQLite metadata · LanceDB indexes<br/>Uploads · Artifacts · Run events"]
    Models["Model Providers<br/>OpenAI-compatible · DeepSeek<br/>OpenCode Go · Ollama"]

    Web --> API
    CLI --> API
    API --> Feature
    Feature --> Runtime
    Runtime --> Store
    Runtime --> Models
    Feature --> Store
~~~

后端按产品功能、运行时和持久化分层：

| 层 | 主要职责 |
| --- | --- |
| Web / CLI | 项目、对话、任务、模型和知识库的交互入口 |
| FastAPI API | 认证、HTTP API、流式事件和前端静态页面 |
| Feature Modules | 项目、对话、任务、模型、联网、知识库、工具和 Skills |
| Agent Runtime | 运行调度、上下文管理、工具调用、权限预检、工作区和 Shell |
| Persistence | SQLite 元数据、LanceDB 索引、上传文件、Artifact 和运行事件 |
| Model Providers | 远程 OpenAI-compatible 接口、DeepSeek、OpenCode Go 和 Ollama |

一次 Agent 运行的主要路径是：

~~~mermaid
sequenceDiagram
    participant U as 用户
    participant R as Run Supervisor
    participant M as 模型
    participant P as Tool Policy
    participant T as 工具
    participant D as 持久化

    U->>R: 提交消息、附件、引用和运行模式
    R->>D: 固定项目、权限和上下文快照
    R->>M: 发送当前上下文与工具 Schema
    M-->>R: 回答或工具调用
    R->>P: 预检路径、权限、锁和审批
    P->>T: 执行已批准的工具
    T->>D: 保存事件、审计、产物和工作区变更
    D-->>R: 返回稳定的工具结果投影
    R->>M: 继续当前运行或压缩上下文
    M-->>U: 流式回答、引用、变更和任务状态
~~~

核心设计包括：

- **项目优先**：工作区是 Agent 的主要上下文，知识库按项目挂载，而不是所有请求都先经过检索。
- **本地优先**：项目文件、对话、运行事件、上传资料和索引默认留在本机；调用远程模型时只发送当前运行所需上下文。
- **可恢复运行**：运行、工具调用、审批、长任务和上下文代际都写入持久化状态，服务重启后可以继续处理。
- **最小授权**：工作区路径使用规范化后的相对路径；外部路径、写操作和高风险命令按策略请求审批。
- **可验证变更**：文件编辑使用版本凭证和精确匹配，工作区变更有审计记录，并支持按运行回退。
- **模块化后端**：产品功能位于 <code>features/</code>，通用执行能力位于 <code>runtime/</code>，持久化和解析分别由独立模块负责。

知识库内部的检索路径为：

~~~mermaid
flowchart LR
    Scope["文件夹 / 标签范围"]
    SQLite["SQLite<br/>确定有效文档"]
    Search["LanceDB<br/>向量 + 全文检索"]
    Fuse["RRF 融合<br/>多查询"]
    Rank["重排"]
    Evidence["父级上下文<br/>证据预算"]
    Answer["带原文定位的回答"]

    Scope --> SQLite --> Search --> Fuse --> Rank --> Evidence --> Answer
~~~

### 详细设计图

以下图表直接使用项目技术报告中的 Mermaid 源码，不依赖 <code>output/</code> 下生成的 PNG。完整图源和设计说明见 [ProvenAct 后端 Agent 技术报告](output/reports/local-rag-backend-agent-technical-report.md)。

#### ConversationRun 状态机

~~~mermaid
flowchart TB
  START(("创建、恢复<br/>或事件唤醒")) --> QUEUED["queued"]
  QUEUED -->|Supervisor 获取执行槽| RUNNING["running"]

  RUNNING -->|需要审批| APPROVAL["awaiting_approval"]
  APPROVAL -->|批准、拒绝或 steer| QUEUED

  RUNNING -->|等待 shell_join| WAITING["waiting_task"]
  WAITING -->|任务事件或 steer| QUEUED

  RUNNING -->|取消请求| CANCELING["canceling"]
  CANCELING -->|执行协程结束| CANCELED["canceled"]
  QUEUED -->|启动前取消| CANCELED
  APPROVAL -->|关闭待审批调用| CANCELED
  WAITING -->|取消关联任务| CANCELED

  RUNNING -->|最终回答已保存| SUCCEEDED["succeeded"]
  RUNNING -->|异常或不完整停止| FAILED["failed"]

  SUCCEEDED --> END(("终态"))
  FAILED --> END
  CANCELED --> END
~~~

#### 拆分后的 Tool Loop

~~~mermaid
flowchart TB
  subgraph S1["1  准备当前轮次"]
    direction LR
    START["构造 ContextBuffer"] --> INPUT["接收 steer 与 RuntimeTask 通知"]
    INPUT --> LIMIT{"预算或轮次已到上限？"}
  end
  subgraph S2["2  获取模型决策"]
    direction LR
    RESUME{"是否恢复审批批次？"} -->|否| MODEL["请求流式模型决策"]
    RESUME -->|是| RESTORE["恢复 pending tool calls"]
    MODEL --> RESPONSE{"模型返回什么？"}
  end
  subgraph S3["3  解析与预检"]
    direction LR
    PLAN["解析 JSON<br/>校验 Schema 与预算"] --> RULES["检查 Skill、恢复与重复调用约束"]
    RULES --> PREFLIGHT["Guard + Tool Policy"]
    PREFLIGHT --> ACTION{"预检结论"}
  end
  subgraph S4["4  执行与提交"]
    direction LR
    EXEC["按资源冲突关系分组执行"] --> RESULT["保存执行、Artifact、引用与文件变更"]
    RESULT --> APPEND["追加完整 Assistant-Tool 结果组"]
    APPEND --> EPOCH["更新状态并检查 Context Epoch"]
    EPOCH --> STOP{"是否停止？"}
  end
  subgraph S5["暂停或结束"]
    direction LR
    PARK["保存 Checkpoint<br/>approval_required"]
    COMPLETE["保存最终回答<br/>completed"]
    INCOMPLETE["生成真实的不完整说明<br/>Run 标记为 failed"]
  end

  LIMIT -->|否| RESUME
  LIMIT -->|是| INCOMPLETE
  RESPONSE -->|出现新的运行中输入| INPUT
  RESPONSE -->|最终回答| COMPLETE
  RESPONSE -->|工具调用| PLAN
  RESTORE --> PLAN
  ACTION -->|需要审批| PARK
  ACTION -->|拒绝| INCOMPLETE
  ACTION -->|允许| EXEC
  STOP -->|否| INPUT
  STOP -->|是| INCOMPLETE
~~~

#### 双层上下文压缩与 Context Epoch

~~~mermaid
flowchart TB
  FORMULA["触发线：input budget - 20,000<br/>目标：min(输入预算的 30%, 48,000)"]
  subgraph CROSS["跨 Run：创建新消息前"]
    direction LR
    C1["测量系统提示、历史、工具 Schema 与当前消息"] --> C2{"达到触发线？"}
    C2 -->|否| C3["继续使用当前 Generation"]
    C2 -->|是| C4["保留最近 6 个完整轮次<br/>最多 16k tokens"]
    C4 --> C5["生成 state、rollup 与 facts"]
    C5 --> C6["校验来源与 Token<br/>CAS 提交新 ContextGeneration"]
  end
  subgraph ACTIVE1["Run 内第一步：确定性压缩"]
    direction LR
    A1["保存 ContextTail 与 usage"] --> A2{"达到触发线？"}
    A2 -->|否| A3["继续工具循环"]
    A2 -->|是| A4["把较早的大结果改为 Artifact 引用"]
    A4 --> A5["保留最近 16k tokens 的完整工具组"]
  end
  subgraph ACTIVE2["Run 内第二步：语义压缩与提交"]
    direction LR
    A6["生成新的结构化上下文状态"] --> A7{"更小、低于目标且静态前缀未变？"}
    A7 -->|是| A8["CAS 提交新 Generation<br/>context_epoch + 1"]
    A7 -->|否| A9["保留原上下文并记录失败"]
    A9 --> A10["连续 3 次失败后<br/>本 Run 不再进行语义压缩"]
  end
  FORMULA -.-> C1
  C6 ~~~ A1
  A5 --> A6
~~~

#### RAG 证据工具流水线

~~~mermaid
flowchart TB
  subgraph R1["1  在冻结范围内召回候选"]
    direction LR
    Q["查询文本与知识范围"] --> EMBED["Embedding 检索"]
    Q --> FTS["全文检索 FTS"]
    EMBED --> V30["Vector Top-30 / query"]
    FTS --> F30["FTS Top-30 / query"]
  end
  subgraph R2["2  融合、重排与过滤"]
    direction LR
    RRF["RRF 融合<br/>k = 60，最多 80 个候选"] --> RERANK["Reranker Top-30"]
    RERANK --> THRESHOLD["evidence_threshold"]
  end
  subgraph R3["3  组织证据并校验引用"]
    direction LR
    ORGANIZE["扩展父块、去除近重复<br/>应用文档配额与 Token 预算"] --> EVIDENCE["SelectedEvidence"]
    EVIDENCE --> CITATION["分配 Evidence ID<br/>校验模型使用的引用"]
    CITATION --> ANSWER["只返回正文实际使用的来源"]
  end
  V30 --> RRF
  F30 --> RRF
  THRESHOLD --> ORGANIZE
~~~

## 技术栈

| 层 | 技术 |
| --- | --- |
| Web | React 19、TypeScript、Vite、React Router |
| API | FastAPI、SQLAlchemy、Uvicorn、Pydantic |
| 元数据 | SQLite |
| 向量与全文索引 | LanceDB、Jieba |
| 文档解析 | Docling、PDF 文本解析、RapidOCR |
| 模型接口 | OpenAI Python SDK、OpenAI-compatible API、Ollama |
| CLI | Node.js、TypeScript、Ink |
| 测试 | Pytest、Vitest、Playwright |

## 安装与部署

### 环境要求

- Windows 10 或 Windows 11
- Python 3.12 或更高版本
- Node.js 22.12 或更高版本
- PowerShell 7（Agent 的 <code>shell</code> 工具使用 PowerShell 7）
- [Ollama](https://ollama.com/download)（仅在使用本地模型或本地 Embedding 时需要）

### 安装

在项目根目录打开 PowerShell：

~~~powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup.ps1
~~~

安装脚本会：

1. 创建 <code>.venv</code> Python 虚拟环境。
2. 安装后端及其运行依赖。
3. 安装并构建 Web 前端。
4. 构建并注册 <code>provenact</code> CLI。

如果需要让脚本同时准备默认 Ollama 模型：

~~~powershell
.\scripts\setup.ps1 -InstallModels
~~~

该选项需要预先安装并启动 Ollama，会下载 <code>qwen3.5:4b</code>、<code>qwen3-embedding:0.6b</code>，并创建 <code>qwen3.5:4b-rag</code>。模型是否启用以及具体使用哪个模型，仍在应用的“模型设置”中选择。

### 开发模式

同时启动 Vite 前端和带 reload 的 FastAPI 后端：

~~~powershell
.\scripts\dev.ps1
~~~

访问 <http://127.0.0.1:5173>。后端运行在 <http://127.0.0.1:8000>，日志和受管进程信息保存在 <code>logs/</code>。

### 本机生产模式

构建前端，并由 FastAPI 提供构建后的静态页面：

~~~powershell
.\scripts\start.ps1
~~~

访问 <http://127.0.0.1:8000>。该脚本默认只监听本机回环地址，适合个人电脑上的本地使用。

停止所有由项目管理的服务：

~~~powershell
.\scripts\stop.ps1
~~~

### CLI

完整安装会自动注册 CLI。首次使用：

~~~powershell
provenact doctor
provenact auth login
provenact
~~~

CLI 与 Web 端共享同一个后端、项目、对话、模型配置和运行记录。无头调用示例：

~~~powershell
provenact ask "检查当前项目结构并说明如何运行"
Get-Content .\prompt.md | provenact ask --quiet
provenact ask "检查报告" --file .\report.pdf --ref src --json
~~~

CLI 的快捷键、管理命令、审批和退出码见 [CLI 使用文档](docs/cli.md)。

### 通过 Cloudflare Tunnel 暴露

如果需要从外部访问，可使用项目提供的 Cloudflare Tunnel 启动脚本。需要先安装 <code>cloudflared</code>，创建命名 Tunnel 并将 token 写入环境变量：

~~~powershell
$env:TUNNEL_TOKEN = "<your-tunnel-token>"
.\scripts\start-public.ps1 -PublicHost app.example.com
~~~

脚本会启用安全 Cookie、HTTPS 标记和指定 Host 校验，并通过 <code>cloudflared</code> 将流量转发到本机后端。公开部署前应先配置 Tunnel 的 DNS 路由，并确认项目数据目录和模型凭据的访问权限。

### 首次登录

首次启动会创建 <code>admin</code> 管理员账户，随机密码写入：

~~~text
data/initial-admin.txt
~~~

打开 Web 页面后使用该凭据登录。首次登录必须设置至少 12 位的新密码；修改完成后，初始凭据文件会被删除。请不要把 <code>data/initial-admin.txt</code> 或 <code>.env</code> 提交到 Git。

## 配置

应用默认可以直接启动。需要自定义配置时，在根目录创建 <code>.env</code>：

~~~powershell
Copy-Item .env.example .env
~~~

常用配置如下：

| 变量 | 作用 |
| --- | --- |
| <code>DATA_DIR</code> | SQLite、上传资料、索引和解析产物的根目录 |
| <code>OLLAMA_BASE_URL</code> | Ollama 的 OpenAI-compatible 地址 |
| <code>LOCAL_CHAT_ENABLED</code> | 是否允许使用本地 Ollama 对话模型 |
| <code>RAG_LOCAL_EMBEDDING_ENABLED</code> | 是否启用本地 Embedding 配置 |
| <code>RAG_AUTO_START</code> | 服务启动时是否自动启动知识库运行时；默认关闭 |
| <code>ALLOWED_HOSTS</code> | FastAPI 接受的 Host 列表 |
| <code>SECURE_COOKIES</code> | HTTPS 部署时启用安全 Cookie |
| <code>PUBLIC_HTTPS</code> | HTTPS 部署时启用 HSTS 和公开访问相关行为 |
| <code>BACKGROUND_WORKER_ENABLED</code> | 是否启用资料解析、清理和运行消费者 |

完整配置和默认值见 [.env.example](.env.example)。检索、解析和重排配置使用 <code>RAG_</code> 命名空间；Agent 运行和上下文配置使用 <code>AGENT_</code>，Shell 使用 <code>SHELL_</code>。旧版全局 <code>RAG_</code> 配置名不会被静默兼容，配置错误时服务会直接提示替换名称。

API Key 通过应用设置保存到系统凭据库，不写入模型配置表或 CLI 配置文件。无 GPU 时，应将 <code>RAG_RERANKER_DEVICE</code> 设为 <code>cpu</code>，或在模型设置中不启用本地重排模型。

## 数据与备份

默认数据目录为项目根目录下的 <code>data/</code>：

~~~text
data/
├─ metadata.db    # 项目、对话、运行、模型配置和用户元数据
├─ lance/         # 知识库向量及全文索引
├─ uploads/       # 导入资料和聊天附件
└─ artifacts/     # Docling 解析结果和工具产物
~~~

其他本地目录：

- <code>model_cache/</code>：Hugging Face、PyTorch、Docling 和 Jieba 缓存。
- <code>ollama_models/</code>：项目脚本使用的 Ollama 模型目录。
- <code>%LOCALAPPDATA%\LocalRAG\private-state\</code>：用户 Skills、上下文产物等应用私有状态。
- <code>%LOCALAPPDATA%\LocalRAG\workspace-snapshots\</code>：工作区快照。
- <code>logs/</code>：后端、前端、解析和受管服务日志。

备份时至少保存 <code>data/</code>；如果需要保留工作区快照和用户 Skills，也应保存 <code>%LOCALAPPDATA%\LocalRAG\</code> 下对应目录。API Key 位于 Windows Credential Manager，需要单独按系统凭据策略备份或重新配置。

更换 Embedding 模型会改变向量维度和索引语义；已有知识库不要直接复用不兼容的 Embedding 配置，建议创建新的知识库并重新导入资料。

## 代码结构

~~~text
backend/
└─ app/
   ├─ features/       # auth、projects、chat、tasks、models、network、knowledge、tools、skills
   ├─ runtime/        # Tool Loop、策略、上下文、Shell、工作区和模型执行原语
   ├─ persistence/    # SQLite、SQLAlchemy、LanceDB 和启动校验
   └─ ingestion/      # 文档解析、OCR 和分块
frontend/
└─ src/
   ├─ app/            # 应用壳和路由装配
   ├─ features/       # 按产品功能组织的页面与状态
   └─ shared/         # API 传输、类型和通用组件
cli/                  # 终端界面、管理命令和无头调用
scripts/              # 安装、启动、停止、模型和验收脚本
docs/                 # CLI、网络、上下文和实现说明
benchmarks/           # Harness-Bench 与 Skill-Harness
~~~

## 测试与构建

安装开发依赖：

~~~powershell
.\.venv\Scripts\python.exe -m pip install -e ".\backend[dev]"
~~~

运行后端测试：

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend\tests
~~~

运行前端测试和构建：

~~~powershell
Push-Location frontend
npm test
npm run lint
npm run build
Pop-Location
~~~

运行 CLI 测试和构建：

~~~powershell
Push-Location cli
npm test
npm run typecheck
npm run lint
npm run build
Pop-Location
~~~

长流程验收和基准测试见 [benchmarks/README.md](benchmarks/README.md)。

## 当前边界

- 当前版本是单用户本地应用，不提供多租户、团队权限或云端数据同步。
- 不包含云盘连接器、音视频处理、目录实时监听或整站爬取。
- Agent 的 Shell 是受策略和审批约束的 PowerShell 7 前台执行能力，不是操作系统级沙箱；脚本内部的动态文件访问仍应按不受信代码处理。
- 项目工作区必须是本机固定磁盘上的普通目录；敏感目录、私钥和常见凭据文件不会作为普通工作区内容读取。
- 生产脚本默认绑定 <code>127.0.0.1</code>。需要公开访问时，应使用 HTTPS、正确的 Host 配置和受控的 Tunnel/反向代理。

## 设计文档

- [ARCHITECTURE.md](ARCHITECTURE.md)：后端分层、工具运行时、上下文管理和检索架构
- [docs/cli.md](docs/cli.md)：CLI 安装、交互快捷键、无头模式和管理命令
- [docs/context-management-refactor-worklog.md](docs/context-management-refactor-worklog.md)：上下文代际、压缩和检查点设计记录
- [docs/skill-system-implementation.md](docs/skill-system-implementation.md)：Skills 的加载、校验、安装和运行时边界
- [docs/network-tools-implementation.md](docs/network-tools-implementation.md)：联网搜索、网页抓取和项目策略
- [benchmarks/README.md](benchmarks/README.md)：长流程验收与基准测试
- [.env.example](.env.example)：配置变量和默认值
