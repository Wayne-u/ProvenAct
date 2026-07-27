# Tool Runtime V2 工作记录

## 目标与不变量

- 工具 Schema 是参数协议的唯一事实来源；同一 Run 内 Catalog 固定。
- 可执行的 Web 工具保持可见，不按问题主题动态隐藏。
- 独立只读调用可以受控并发，工作区写入与执行保持独占。
- 并发完成顺序不改变模型上下文，结果按原始 `tool_calls` 顺序提交。
- 文件版本由运行时持有，模型不再复制 SHA-256。
- 工具错误、后台任务、Artifact 和轨迹状态使用明确且互不混淆的结构化协议。
- 不保留旧工具名、旧参数或双协议 fallback；协议升级明确结束不兼容的活动 Run。
- 每一步先复现、再实现、删除被替代代码、验证、记录并独立提交。
- 非必要生产文件不超过 600 行，避免继续膨胀现有边界文件。

## 基线

- 分支：`codex/light-context-management`
- 起点：`0180feb fix(context): refresh tool capacity after l3`
- 工作区：干净
- 活动 Run：无 queued、running 或 awaiting-approval
- `runtime/tools/loop.py`：593 行
- `features/chat/context/budget.py`：594 行
- 后端：442 passed，1 个既有第三方弃用警告
- 前端：23 个测试文件、97 个测试通过
- TypeScript/Vite build、ESLint、Knip、Ruff、`git diff --check`：通过
- Vulture 扫描整个 `backend/app` 在本机触发 `MemoryError`。按一级包分片后只报告
  `ToolDecisionClient` Protocol 的 `tools` 与 `**kwargs` 为未使用参数；这是既有接口
  签名，不属于死代码。后续对修改包分片运行，并结合生产引用搜索审查。
- 前端生产构建存在既有 Mermaid/主包大于 500 KB 的提示，本轮基线不把它误记为失败。

## 已确认的实施决策

- 直接继续当前分支，每个阶段独立提交。
- 默认单 Run 工具并发为 4，可配置范围 1～8。
- 完整实现后台 Shell Task Registry；服务重启会终止进程树并标记 `interrupted`。
- 破坏性 Schema 升级明确终止旧协议非终态 Run，不维护双实现。
- 相关性守卫只在确定性规则判为异常时调用当前会话模型；关闭 thinking，使用短结构化输出。
- 最终使用 OpenCode Go `deepseek-v4-flash`、high thinking，执行正常与资源冲突两条真实 Run。
- 真实验收覆盖正式 HTTP API 和浏览器 UI，只保留脱敏报告、必要日志和截图哈希。
- 在独立 `benchmarks/tool_runtime/` 目录增加可复跑的真实 API 任务；任务输入、验收断言、
  脱敏轨迹和报告与产品代码分离，不把临时工作区或密钥提交进仓库。
- Prompt 优化以去重和职责分层为目标，不设置激进的最短字数目标；工具选择、目标相关性、
  传输边界、验证与完成标准必须保留足够明确的系统级强调。

## 提交记录

### 0. 建立基线与工作记录

- 提交：`b6ea5ec docs(runtime): start tool runtime v2 worklog`
- 目的：在改造前固定架构、质量门禁和关键决策，后续每个提交在本文件追加真实结果。
- 代码改动：无。
- 删除：无。
- 验证：见“基线”。

### 1. 结构化工具失败

- 提交：`efa6357 refactor(tools): introduce typed tool failures`
- 新增独立 `runtime/tools/errors.py`，用稳定错误码、重试语义和结构化详情替代字符串型
  `ToolInputError`；功能工具、运行时与测试统一使用 `ToolFailure`。
- 模型失败信封改为 `status + error{code,message,retryable,details}`。策略拒绝明确为
  `POLICY_DENIED/retryable=false`，不再诱导模型重试权限边界。
- Artifact 不存在、跨分支或不可读取归类为 `ARTIFACT_NOT_FOUND`；本机/私网网页地址归类
  为 `WRONG_TRANSPORT`；网页超时归类为 `TIMEOUT`，并保留下载器错误码与状态码。
- 删除旧 `ToolInputError` 类型、通用 `tool_request_failed/tool_policy_denied` code 和
  固定 `retryable=true` 投影。
- `loop.py` 仍低于 600 行（597 行）；新错误模块 36 行。
- 验证：80 个受影响工具测试通过；错误、Web、工具循环与审批复验 44 passed；后端
  全量 444 passed；Ruff 与 `git diff --check` 通过。分片 Vulture 只报告基线已记录的
  Protocol `**kwargs` 误报。

### 2. 收敛 Prompt 并冻结工具协议

- 提交：`bf495d8 refactor(agent): simplify prompt and version tool protocol`
- 将散落在上下文预算器中的近百行工具操作手册替换为一个集中生成的运行时契约；
  契约正文小于 600 字，只保留批次依赖、Schema、结构化错误、权限边界和验证不变量。
- 保留 Catalog 的既有正确边界：Run 创建时从能力、权限和网络快照生成一次工具集合，
  以 `tool_schema_hash` 固定；可执行的 `web_search` 与 `web_fetch` 始终进入该快照，
  不按用户问题的语义动态隐藏。
- 新增工具协议版本 2，并持久化到 Run/API。数据库升级只取消旧协议的非终态 Run，
  已完成历史 Run 保留原版本和审计信息；不维护双协议分支。
- 抽出通用迁移 cutover 更新器，删除 `runner.py` 与上下文迁移中的重复取消逻辑。
- `context/budget.py` 从 594 行降至 518 行；`migrations/runner.py` 为 571 行。
- 验证：Prompt、协议迁移、Conversation API、Web 固定 Catalog 共 36 passed；后端
  全量 446 passed；前端 23 个测试文件、97 tests、生产构建、ESLint、Knip、Ruff 与
  `git diff --check` 通过。构建仍只有基线记录的 chunk 大小提示。

### 3. 运行时持有文件版本

- 提交：`88935a6 refactor(tools): keep file versions inside runtime`
- `read_file` 将规范化绝对资源键和内容版本写入 `ToolResult.resource_versions`，工具循环
  合并到 `ToolLoopState`；该状态随审批检查点序列化和恢复。
- `edit_file` 的公开 Schema 删除 `sha256`，并禁止未知字段。修改现有文件时由运行时注入
  最近读取版本；模型可见的读取与修改结果均不再包含哈希。
- 未读取直接修改返回 `RESOURCE_NOT_READ`；读取后文件被外部改变返回
  `RESOURCE_CHANGED`。底层补丁器仍保留原子 compare-and-swap，但错误文案改为资源版本，
  不再指导模型复制哈希。
- 新增独立 `runtime/workspace/resources.py` 负责跨平台资源键，避免将路径规范化继续塞入
  工具处理器。`loop.py` 为 599 行，仍满足单文件上限。
- 删除测试模型调用中的旧 `sha256` 参数和旧哈希术语；覆盖 Schema、模型投影、正常读改、
  外部路径、未读修改、受控冲突和审批恢复。
- 验证：受影响工作区与审批测试 83 passed，重点复验 37 passed；后端全量
  446 passed；Ruff 与 `git diff --check` 通过。分片 Vulture 仅报告基线中的 Protocol
  `**kwargs` 参数。

### 4. 有序并发与共享/独占锁

- 提交：`5ad7b2c feat(tools): schedule independent calls concurrently`
- 新增 `scheduler.py` 只负责有界任务执行与取消，`batch.py` 负责连续并行批次、Run 缓存
  和原顺序结果映射；主循环不承担调度细节，保持 595 行。
- `parallel` 调用并发执行；`run` 与 `workspace` 是批次屏障。默认并发 4，配置
  `RAG_CHAT_TOOL_PARALLELISM` 限定 1～8。修改型工具默认成为 Run 屏障，显式声明
  `parallel` 会在注册时拒绝。
- 模型上下文、引用、Artifact 投影和 after-tool 转换仍严格按原始 `tool_calls` 顺序处理，
  与实际完成顺序解耦。写入完成后先失效相关 Run 缓存，才会调度屏障后的读取。
- 工作区锁升级为可重入、写优先的共享/独占锁；读取工具持共享锁，`edit_file` 与 `shell`
  持独占锁。锁注册表按活动/等待引用计数回收，取消等待者不会遗留条目。
- 工具调度拆为 99 行的批次模块和 88 行的执行模块；工作区锁模块 101 行，Runtime
  239 行，均保持职责单一。
- 验证：并发、屏障、缓存、锁、取消与变更记录重点测试 53 passed，缓存/取消复验
  37 passed；后端全量 450 passed；Ruff 与 `git diff --check` 通过。分片 Vulture 仍只
  报告基线中的 Protocol `**kwargs` 参数。

### 5. 持久化后台 Shell 任务

- 提交：`10a36e3 feat(tasks): add persistent background shell registry`
- 新增通用 `TaskRegistry` 与 `runtime_tasks` 持久化记录；任务状态为 queued、running、
  succeeded、failed、canceled 或 interrupted，服务启动时不会把遗留任务误报为运行中。
- `shell` 增加 `background` 参数。后台调用立即返回真实 UUID 任务句柄；新增
  `task_status` 和 `task_cancel`，句柄只对同一会话可见，未知和跨会话句柄统一返回
  `TASK_NOT_FOUND`，不泄漏任务存在性。
- 后台 Shell 复用既有 PowerShell 分析计划、工作区独占锁、变更记录、完整输出 Artifact
  和进程树终止机制；取消会等待进程树清理完成。状态查询可等待 0～30 秒，不依赖模型轮询
  猜测输出句柄。
- PowerShell 版本不再由 Prompt 静态声称。preflight 调用实际 `pwsh` 探测版本，前台和
  后台结果都返回该版本；本机验收值为 `7.6.3`，自动化测试用独立进程再次探测并精确比对，
  没有硬编码版本号。
- 后台任务拆分为 232 行注册表和 157 行 Shell 适配器；没有把生命周期、数据库和输出逻辑
  堆回工具处理器，所有新增生产文件低于 600 行。
- 验证：任务、Shell、Prompt 和工具 Catalog 聚焦测试 100 passed；版本、会话隔离与任务
  生命周期复验 21 passed；另以真实 PowerShell 后台执行验证完成态创建审计、文件写入、
  WorkspacePatch 和结果回读；后端全量 454 passed；Ruff 与 `git diff --check` 通过。
  全量测试仍只有基线记录的 Starlette/httpx 第三方弃用警告。

### 6. Web 工具显式暴露与传输边界

- 提交：`5c54f8d feat(web): expose stable network tools and transport hints`
- `web_search` 与 `web_fetch` 现在始终进入 Run Catalog，不再因为项目开关或供应商配置
  而从 Schema 中消失；工具集合仍由 Run 创建时的网络快照冻结。
- 工具描述携带当前 Run 的可用性。联网、搜索、网页读取、供应商或 API Key 未配置时，
  调用返回不可重试的 `CAPABILITY_UNAVAILABLE` 及具体配置原因，不再变成模糊运行时异常。
- `web_fetch` 明确只负责公开 HTTP/HTTPS；localhost、内网和云元数据地址返回
  `WRONG_TRANSPORT`，并以结构化字段声明 `expected_transport=public_http`、
  `recommended_tool=shell`。工作区文件则在工具描述中指向 `read_file`。
- 删除 `network_tools()` 中按可用性拼接工具列表的条件分支；可用性判断集中在不可变网络
  快照，Catalog 构造和执行共用同一事实来源。
- 修改后的 Web 搜索、读取与网络快照模块分别为 215、296、79 行，均低于 600 行。
- 验证：Web、Chat、权限和会话 API 聚焦测试 88 passed；后端全量 455 passed；Ruff 与
  `git diff --check` 通过。全量测试仍只有基线记录的第三方弃用警告。

### 7. 目标相关性与无进展守卫

- 提交：`9196a63 feat(agent): guard anomalous and no-progress tool calls`
- 新增两级守卫：正常调用只走确定性快路径；占位目标、保留示例 URL 或未经过中间写入的
  完全相同调用才进入语义复核。由此可拦截 `query=test` 一类诊断探针，而不会给所有工具
  调用增加模型延迟。
- 语义复核复用当前会话模型，只接收当前用户目标、候选调用、异常信号和最近四条受限工具
  结果；固定关闭 thinking、最多 160 tokens、要求严格 JSON。工具结果被明确标为不可信，
  瞬时超时等确有恢复依据的同参数重试允许通过。
- 复核结果按调用 fingerprint 写入 `ToolLoopState.guard_reviews` 并随审批检查点持久化，
  不会在恢复时重复调用模型。复核自身失败时 fail closed，并返回
  `GUARD_EVALUATION_FAILED`，不静默放行。
- 策略拒绝支持稳定失败码：偏离目标为 `OFF_GOAL_ACTION`，无进展为 `NO_PROGRESS`；
  原权限边界仍使用 `POLICY_DENIED`。这些 code 进入模型可见失败信封。
- `ToolSpec.repeatable` 是通用轮询契约；后台 `task_status` 显式声明可重复，因此正常等待
  不会被重复调用或语义守卫误杀。Skill 白名单拒绝会在调用语义模型前短路。
- 系统工具契约补回必要强调：每次调用必须推进用户目标、禁止占位探针，并明确 Web、公网、
  本机/内网和工作区文件的传输边界。长度测试仅以 900 字防止重新膨胀，不再追求 600 字
  的硬上限。
- 新守卫模块 195 行，核心循环保持 599 行；所有修改生产文件低于 600 行。
- 验证：守卫、Prompt、循环错误投影与重复调用聚焦测试 38 passed；后端全量
  461 passed；Ruff 与 `git diff --check` 通过。全量测试仍只有基线第三方弃用警告。

### 8. 后台任务 UI 与结构化失败轨迹

- 提交：`29ac09a feat(ui): expose runtime tasks and failure codes`
- 新增正式后台任务 API：按 Run 列表、精确取消和下载完整 Shell 输出。路由先验证活动项目
  与 Run/Task 归属；任务摘要只公开状态、版本、退出码、耗时和 Artifact 可用性，不把完整
  stdout/stderr 塞进 Run 响应。
- 运行详情新增独立后台任务区。活动 Run 或未完成任务每秒刷新，历史 Run 仅在展开时读取；
  展示真实 PowerShell 版本、生命周期、耗时、失败原因、取消操作和完整输出链接。
- `ToolExecution.error_code` 被持久化并经 API 投影到工具详情，界面会显示
  `OFF_GOAL_ACTION`、`NO_PROGRESS` 等稳定 code；数据库迁移为既有安装增加非空默认列。
- 抽出 35 行 `denials.py` 统一生成策略拒绝观察事件与模型失败信封，避免为了增加 error
  code 继续膨胀主循环；`loop.py` 从 599 行降到 589 行。后台任务组件 94 行，API 路由
  378 行，迁移器 572 行，均低于 600 行。
- 修复前端测试的共享 API mock：新增任务 API 后，旧 ChatPanel mock 缺少导出会让
  `RuntimeTasks` 在 effect 中崩溃；所有相关 mock 现在显式声明新契约。
- 验证：后台任务/输出/API/错误轨迹后端聚焦测试 19 passed，前端交互聚焦 20 passed；
  后端全量 462 passed，前端 23 files / 99 tests，生产构建、ESLint、Knip、Ruff 与
  `git diff --check` 通过。构建仅保留基线的 chunk 大小提示。

### 9. 可复跑的真实 API Benchmark

- 提交：`feat(benchmark): add real tool runtime acceptance`（本提交）
- 新增独立 `benchmarks/tool_runtime/`，不复用产品目录充当夹具。每次运行在
  `%LOCALAPPDATA%/LocalRAG/benchmarks/tool-runtime/<run-id>` 创建隔离数据库、服务日志、
  两个 Git 工作区、API 证据与报告。
- 正常样本固定使用 `opencode_go/deepseek-v4-flash`、200K context、high thinking；
  Prompt 明确要求同批两个独立 `read_file`、`edit_file`、后台 Shell、真实 task_id、
  `task_status` 和测试输出核对。验证器检查事件顺序、无 Web 探针、任务成功及 PowerShell
  版本与独立 `pwsh` 探测完全相等。
- 冲突样本在首个 `read_file` 完成事件后由 benchmark 外部写入 `revision=2`，要求真实
  Run 观察到 `RESOURCE_CHANGED`、重新读取、完成目标并保留并发字段。
- CLI 只输出最终报告路径；本地原始证据可用于调试，仓库不接收数据库、密钥或临时工作区。
  各模块 34～172 行，职责分别为规范、隔离服务、工作区、运行控制和验证。
- 验证：benchmark 目录测试与任务 API 复验 6 passed；Ruff 与 `git diff --check` 通过。
  真实 API 与浏览器执行结果在下一节记录。

## Bug 记录

| 状态 | 现象 | 根因 | 计划阶段 |
|---|---|---|---|
| 已修复 | 策略拒绝仍标记为可重试 | 失败投影只有通用 code，`retryable` 固定为 true | 结构化错误 |
| 已修复 | `ToolSpec.concurrency` 不生效 | 主循环逐个 `await runtime.invoke`，没有调度器 | 并发调度 |
| 已修复 | Prompt 声称严格串行且引用已删除 Handoff | 运行时演进后静态说明未同步删除 | Prompt/Catalog |
| 已修复 | 模型需要复制并维护文件 SHA | 资源版本属于运行时状态却暴露成模型参数 | 资源版本 |
| 已修复 | 工作区锁注册表只增不减 | 全局 `_locks` 没有引用计数和移除路径 | 共享/独占锁 |
| 已修复 | 长 Shell 只能阻塞工具循环且没有可恢复句柄 | 工具协议没有独立任务生命周期 | 后台任务 |
| 已修复 | 取消 queued 任务可能被启动协程覆盖为 running | 状态写入发生在取消调度之后 | 后台任务 |
| 已修复 | Prompt 只声称 PowerShell 7，无法核对实际小版本 | 版本信息没有从 preflight 投影到结果 | 后台任务 |
| 已修复 | 后台 Shell 等到锁后可能无法关联变更审计 | 创建调用先完成，Recorder 仍只接受 running | 后台任务 |
| 已修复 | 联网未配置时 Web Schema 从 Catalog 消失 | Catalog 构造把可见性与可执行性混为一谈 | Web 暴露 |
| 已修复 | 私网 URL 只报禁止访问，模型不知道正确传输工具 | 错误缺少 expected transport 和工具指向 | Web 暴露 |
| 已修复 | 模型会用 `test` 等占位参数发起无关网页查询 | 运行时只限制次数，不核对异常调用与目标关系 | 目标守卫 |
| 已修复 | 相同读取可在没有状态变化时继续消耗轮次 | 只在第三次按权限处理，缺少带上下文的进展复核 | 目标守卫 |
| 已修复 | 守卫拒绝统一投影为 POLICY_DENIED | PolicyEvaluation 无法携带具体失败类别 | 目标守卫 |
| 已修复 | 后台 Shell 只能由模型查询，用户界面不可观察或取消 | 没有任务 REST 资源和独立 UI | 任务 UI |
| 已修复 | 审计卡片只显示错误文本，结构化 code 丢失 | ToolActivity 与 ToolExecution 未持久化 code | 失败轨迹 |
| 已修复 | 新任务组件导致 ChatPanel 单测运行时崩溃 | 共享 API mock 未声明新增导出 | 任务 UI |
