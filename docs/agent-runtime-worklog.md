# Agent Runtime 改造运行记录

本文档按独立提交记录 Agent 工具契约、并发运行和 Plan Mode 改造。每个阶段记录改动意图、
架构原因、删除的旧路径与验证结果；提交标题与 Git 历史一一对应。

## 1. `refactor(agent): stabilize prompt and tool contracts`

### 做了什么

- 将目标相关性、Schema 完整性、句柄与版本不可猜测、失败后定向修正等通用规则移入稳定的
  第一条 system message。
- 将文件定位、正文搜索、Artifact provenance 和公开 Web 路由保留在对应 ToolSpec 描述中。
- Web 工具描述不再拼接当前 Run 的可用性，联网关闭时工具仍可见，并由执行策略返回确定性
  `CAPABILITY_UNAVAILABLE`。
- 工具协议从 v2 升级至 v3，明确这是本轮改造唯一一次预期的基础前缀切换。

### 为什么

运行配置不应改变工具 Schema；否则 Default/Plan、联网开关或权限变化都会破坏缓存稳定前缀。
模型在发出工具调用前需要一份短而稳定的行为契约，而不是等到调用失败后由服务端猜测修复。

### 删除

- 删除动态 runtime prompt 中与 ToolSpec 重复的文件/Web 路由和 Schema 纪律。
- 删除 Web ToolSpec 中根据运行配置拼接的 availability 文案。

### 验证

- `python -m pytest backend/tests/test_chat.py backend/tests/test_network_search.py
  backend/tests/test_web_fetch.py backend/tests/test_conversation_api.py
  backend/tests/test_tool_protocol_migration.py -q`
- 结果：45 passed。

### 后续发现并独立修复

- 全量检查发现协议常量升至 v3 后，迁移仍沿用 v2 migration id 且只取消 `<2` 的活动 Run。
- 新增 v3 migration id，并将所有 `<3` 的活动 Run 确定性取消；历史终态 Run 保留不变。

## 2. `refactor(runtime): introduce execution profiles and scoped locks`

### 做了什么

- 新增 `ToolExecutionProfile`，统一描述工具的 effect、访问粒度、工作区根、路径集合和是否可组批。
- 工作区锁支持 `path_read`、`path_write`、`workspace_read` 和 `workspace_write`；不同路径写入
  可共存，全局读取与任何路径写入互斥。
- Scheduler 根据已验证参数和 preflight context 解析 Profile，只并发连续且两两兼容的调用，
  并继续按模型原始顺序投影结果。
- 精确 `read_file` 使用路径读锁；仓库检查、文件查找、正文搜索和 Git diff 使用一致性工作区读锁。

### 为什么

原来的 `parallel/run/workspace` 同时承担批处理和锁语义，无法表达“不同文件可并发、全局扫描
必须一致”。执行 Profile 让参数验证之后的真实访问范围成为调度、锁和审计的共同依据。

### 删除

- 删除 ToolSpec 的 `effect`、`concurrency`、`workspace_root` 三套旧字段。
- 删除 ToolRuntime 按 `concurrency` 二选一获取锁的分支。
- 删除上下文预算、事件和 memo 对旧 effect 字段的引用。

### 验证

- 并发、工具循环、审计、取消与回滚定向测试：89 passed。
- 完整 Backend 测试：467 passed。
- Ruff：通过。

## 3. `feat(edit): parallelize independent file mutations`

### 做了什么

- `edit_file` 根据规范化目标路径生成 `path_write` Profile；创建文件额外锁定父目录，不同路径
  编辑可以在同一批次、同一 Run 和跨 Run 并发。
- Patcher 在路径锁内完成版本校验、临时文件落盘、原子替换与失败回滚，并返回仅描述本次实际
  修改的 `WorkspaceMutationReceipt`。
- 审计记录器根据回执写入目标文件的前后内容、hash、大小、mtime 和 mode，不再为路径级编辑
  扫描整个工作区；路径级 `WorkspacePatch` 的 tree id 为空，完整工作区操作仍保留 tree id。
- 增加数据库迁移，将 `before_tree_id` 和 `after_tree_id` 改为可空。
- 首次并发写审计对象时只串行化裸 Git 对象库初始化，避免两个调用同时执行 `git init`；
  初始化后的对象写入保持并发。
- 路径写入和回执持久化作为一个不可拆分的受保护任务完成；调用取消会等待审计收尾后再向上传播。

### 为什么

全工作区快照会把其他并发调用的修改错误归到当前工具名下，也会迫使所有编辑串行。精确回执让
锁粒度和审计粒度一致：互不相关的文件可以真正重叠执行，同一文件则在获得锁后重新校验 sha256，
确定性拒绝陈旧版本。

### 删除

- 删除 `edit_file` 的全工作区前后快照审计路径。
- 删除 Patcher 在锁外准备修改和校验版本的路径。
- 不保留路径级审计与旧全树审计的双轨选择。

### 验证

- 精确审计、并发编辑、版本冲突、迁移、取消、回滚与工具循环定向测试：80 passed。
- 不同文件编辑测试通过线程屏障确认真实重叠，且两个 `WorkspacePatch` 各自只包含目标文件。
- 同文件两个并发编辑：一个成功，另一个返回 `RESOURCE_CHANGED`。
- 完整 Backend 测试：471 passed，1 个第三方弃用警告。
- Ruff：通过。

## 4. `feat(shell): parallelize strict read-only PowerShell`

### 做了什么

- 新增 PowerShell effect classifier。只有每个命令都属于明确只读表、参数可静态分析、没有写路径、
  输出重定向、动态调用、解释器执行、环境变量修改或静态方法调用时，才生成 `workspace_read`；
  任何未知项直接生成 `workspace_write`。
- Shell ToolSpec 根据审批后的不可变 `ShellPlan` 动态解析执行 Profile；同工作区只读命令可并发，
  非只读命令独占工作区，不同工作区的非只读命令可并发。
- 新增全局 PowerShell 进程门 `RAG_SHELL_PROCESS_PARALLELISM`，默认 4，并按事件循环维护真实
  Semaphore，限制所有工作区合计的活动 PowerShell 进程。
- 前台 PowerShell 不再在 Executor 内重复获取固定独占锁，统一服从 ToolRuntime 的 Profile。
- 后台 Shell 将完整 plan、plan hash、effect 和 access 持久化到 `RuntimeTask`；实际执行前从
  任务记录重新读取并校验，随后在进程完整生命周期内持有对应工作区锁和进程槽。
- 严格只读 Shell 不创建 WorkspaceMutationRecorder；非只读前台与后台 Shell 继续在工作区
  独占锁内做完整快照审计。

### 为什么

命令是否只读取决于审批后的 PowerShell AST 计划，不能由静态 ToolSpec 猜测。把分类结果同时用于
Scheduler、工作区锁和审计，才能既提高安全读取的吞吐，又保证未知命令不会与任何工作区写入重叠。
后台任务必须持久化并复核同一计划，否则 handler 返回后会丢失调用时的锁和审批语义。

### 删除

- 删除 `PowerShellExecutor` 固定 `exclusive=True` 和 `lock_root` 的重复锁路径。
- 删除后台 Shell 无条件创建全工作区快照的路径。
- 删除 Shell 永久固定为 `workspace_write` 的 ToolSpec 执行配置。

### 验证

- Shell、权限、后台任务、命令执行器与工作区锁定向测试：91 passed。
- 受控竞态测试确认：同工作区只读峰值为 2、写入峰值为 1，不同工作区写入峰值为 2；
  全局进程门设为 2 时第三个 PowerShell 等待。
- 后台任务运行期间 workspace writer 无法进入；任务正常结束或取消后锁释放。
- 实际 `pwsh -NoLogo -NoProfile -NonInteractive` 报告版本：7.6.3。
- 完整 Backend 测试：477 passed，1 个第三方弃用警告。
- Ruff：通过。

## 5. `feat(runs): supervise concurrent conversation runs`

### 做了什么

- 新增 `ConversationRunSupervisor`，维护 `run_id → asyncio.Task`，按 Run 的
  `updated_at/created_at/id` 顺序补满空闲槽位，默认并发数由 `RAG_CHAT_RUN_PARALLELISM=4`
  控制。
- Supervisor 独立处理精确取消、任务清理、错误隔离和服务关闭；审批中的 Run 在处理函数返回后
  释放槽位，批准后恢复为 queued 时由下一次调度重新进入。
- JobWorker 每轮只让 Supervisor 补充会话 Run，不再等待单个聊天结束；Ingestion、Storage cleanup
  与 Knowledge cleanup 仍保留原有串行处理顺序。
- 本地推理锁改为共享、按事件循环管理的可配置 Semaphore，
  `RAG_LOCAL_INFERENCE_PARALLELISM` 默认 1；本地聊天、Embedding 和 unload 继续经过同一入口。

### 为什么

会话 Run 的生命周期、并发容量和精确取消与资料摄取的串行队列不是同一种责任。独立 Supervisor
可以让四个远程会话真实并行，同时保留数据库“同一 Conversation 只能有一个活动 Run”的唯一约束，
并通过共享本地推理门避免多个 Run 同时占用本地模型。

### 删除

- 删除 JobWorker 的单例 `active_run_id`、`active_run_task` 和对应线程锁。
- 删除 Worker 等待一个 Conversation Run 完成后才能扫描下一个 Run 的串行分支。
- 删除固定的全局 `asyncio.Lock` 本地推理实现。

### 验证

- Supervisor、取消/恢复、后台队列、RAG Runtime 与会话 API 定向测试：28 passed。
- 容量测试确认前 4 个 Run 同时活动，第 5 个保持 queued；释放一个槽位后第 5 个进入。
- 审批等待与单 Run 异常都释放槽位；取消一个 Run 时其他活动 Run 保持运行；关闭时请求取消全部。
- 本地推理门在 4 个竞争调用下实测峰值为 1。
- 完整 Backend 测试：481 passed，1 个第三方弃用警告。
- Ruff：通过。

## 6. `feat(plan): add independent read-only plan runs`

### 做了什么

- 增加公开 `AgentMode = "default" | "plan"`；Conversation 保存下一次 Run 的模式偏好，
  ConversationRun 在创建时保存不可变快照。RunCreate 可显式覆盖，未提供时读取 Conversation
  偏好；重启旧 Run 时保留旧 Run 模式。
- Conversation PATCH 可以只更新模式而不创建消息或 Run；活动 Run 存在时禁止切换。Plan 完成后
  切回 Default 不会自动发送。
- 在稳定第一条 system message 之后注入 AgentMode 动态消息。Plan 消息明确调查边界和最终
  Markdown 计划结构；Default/Plan 使用完全相同、按名称排序的 Tool Schema。
- ToolRuntime 在工具自身 preflight 完成并解析动态执行 Profile 后强制 Plan 策略：
  所有 `mutating` Profile 在 handler 前返回 `POLICY_DENIED`。
- `task_cancel` 保持 mutating effect，使 Plan 能确定性拒绝进程取消；Skill 内容激活、文件
  读取、仓库扫描、Web 读取和严格只读 Shell 保持可用。
- 数据库迁移为既有 Conversation 和 ConversationRun 增加 `agent_mode`，默认 `default`；
  Fork 会复制会话偏好与历史 Run 快照。

### 为什么

Plan Mode 是独立 Run，而不是同一 Run 内的隐藏状态切换。模式快照保证运行期间语义不可变；
服务端基于审批后真实 Profile 执行只读边界，既不依赖模型自觉，也不需要为 Plan 隐藏写工具，
因此不会改变工具 Schema 或稳定前缀。

### 删除

- 不增加 EnterPlanMode、ExitPlanMode 或“执行计划”工具。
- 不增加 Plan 完成后的自动发送、自动 Run 创建或 `plan_source_run_id`。
- 不通过动态增删工具实现只读模式。

### 验证

- API 测试确认：模式 PATCH 不创建消息，活动 Run 中切换返回 409，Run 模式在偏好切换后不变，
  显式 Run 模式不反写 Conversation。
- 策略测试确认：read_file 与严格只读 Shell 可用；edit_file、写/后台写 Shell、Skill 安装、
  Skill 脚本和 task_cancel 均返回 `POLICY_DENIED`。
- 真实工具循环测试中模型请求 edit_file：未创建文件、WorkspacePatch 为 0，Run 随后成功输出
  含目标、范围、顺序、迁移、验收和未决问题的 Markdown 计划。
- Default/Plan 实际 Run 的 `tool_schema_hash` 相同；stable-prefix hash 在模式、Web 开关、
  本地/远程运行消息和权限变化之间相同。
- 完整 Backend 测试：486 passed，1 个第三方弃用警告。
- Ruff：通过。

## 7. `feat(ui): expose plan and default run modes`

### 做了什么

- ChatComposer 复用现有 SelectMenu 增加 Default/Plan 选择器；Plan 明确描述为独立调查与规划，
  选择器在活动 Run 和其他会话操作期间锁定。
- 新增语义独立的 `useAgentMode`，统一处理新会话默认模式、已有 Conversation 模式同步、
  PATCH 失败回滚，以及最近一次 Plan Run 是否成功完成。
- 新建 Conversation 时携带当前模式；已有 Conversation 切换模式只 PATCH 偏好。创建 Run
  显式携带当前模式快照，避免 UI 与服务端偏好之间产生竞态。
- Plan Run 成功后显示“切换到 Default”按钮；该按钮只更新 Conversation 模式，不提交输入、
  不调用 createRun。每个 Run 的折叠轨迹显示不可变的 Default/Plan 模式标记。
- 完善桌面与窄屏样式，并补齐前端 Conversation、ConversationRun 和 RunCreateInput 类型契约。

### 为什么

模式是 Conversation 的下一次 Run 偏好、Run 的不可变快照，不是 Composer 内的临时开关。
独立 hook 把同步和回滚边界集中起来，避免继续扩大 ChatPanel；ChatPanel 保持 600 行，
没有为了行数拆散聊天提交或事件流职责。

### 删除

- 不增加 Plan 完成后的自动发送、自动 Run 创建或隐藏的执行计划状态。
- 不复制一套 Plan Composer，不通过前端隐藏工具模拟服务端只读策略。

### 验证

- Composer/Panel 定向测试：27 passed，覆盖模式持久化、活动 Run 锁定、Plan 完成按钮不提交，
  以及 Run 模式标记。
- 完整 Frontend 单测：102 passed。
- ESLint 与 Knip dead-code 检查：通过。
- TypeScript 与 Vite production build：通过；仅保留既有的大 chunk 提示。

## 8. `test(agent): add live API benchmark and final acceptance`

### 做了什么

- 新增 `benchmarks/agent_runtime/`：任务定义、隔离 fixture、正式服务运行器、评分器、
  harness 测试、README 和脱敏验收摘要。原始 API 证据、复制数据库和日志只写入忽略的
  output 或 `%LOCALAPPDATA%` 目录。
- 真实套件严格检查远程模型工具调用与 Tavily 连通性，缺失时非零退出；不 mock 模型或工具，
  不跳过任务，不替换 provider。按用户后续决定，不执行本地模型真实任务。
- 套件覆盖本地定位零 Web、公网问题必须 Web、两文件并发 edit 与精确审计、stale-sha、
  跨会话同文件冲突、Plan 零修改、五个远程 Run 的 4 槽容量、PowerShell 只读并发和写互斥，
  以及 Default/Plan、Web 开关和权限变化下的稳定前缀/cache lineage。
- 前台 Shell 结果增加动态 `PowerShell <version>` 回执，既不在稳定 Schema 中硬编码版本，
  也让真实 API 验收能够核对分析器实际使用的 7.6.3。
- AcceptanceApi 的 Conversation/Run helper 支持显式 AgentMode 与 PermissionMode；
  通用 BenchmarkServer 支持传入严格运行配置。
- 更新 ARCHITECTURE，记录 execution profile、多粒度锁、Run Supervisor、Plan Mode、
  PowerShell 分类和稳定前缀边界。

### 为什么

单元测试能证明确定性锁与策略语义，但无法证明真实模型会按工具契约行动、Provider 能实际
返回工具调用、并发峰值会在正式服务中出现。真实 API 套件把模型行为、安全边界、审计归属和
运行配置放在同一条端到端链路中验收。

### 删除

- 根据用户决定删除本地模型真实验收任务和透明模型代理，不保留未使用代码。
- 不提交原始模型内容、API Key、复制数据库、工作区或服务日志。
- 不增加缺 provider 时的 skip、替代 provider、自动重试或放宽断言。

### 验证

- Benchmark/harness 与 PowerShell 定向测试：28 passed；Ruff：通过。
- 首轮真实套件完成全部任务，发现评分器把 `latest` 中的 `test` 误判为占位查询，并额外要求
  locator 重复 read_file；修正为词边界匹配和原始“定位且零 Web”目标后增加回归测试。
- 第二轮真实 API Benchmark：PASS，177.4 秒；Run 峰值 4、第 5 个 queued，Shell 进程峰值
  4，写 Shell 2.685s/5.469s，PowerShell 7.6.3。
- Plan 工作区与审计变更均为 0；并发 edit 只归属 `alpha.txt`/`beta.txt`；stale-sha 和
  跨会话样本均恰好出现一次 `RESOURCE_CHANGED`。
- Default/Plan、Web 启用/停用和权限变化使用相同 stable-prefix hash 与 tool-schema hash，
  lineage 未记录 `stable_prefix_changed`。
- 完整 Backend：487 passed，1 个第三方弃用警告，133.23 秒。
- 完整 Frontend：102 passed，9.48 秒；ESLint、Knip、TypeScript/Vite production build
  全部通过，仅保留既有的大 chunk 提示。
- Ruff 与 Vulture（90% confidence）：通过，无新增死代码。
- Playwright E2E：8 passed，28.1 秒（命令总耗时 33.6 秒），使用 4 workers 完成真实浏览器验收。

## 9. `test(agent): move actual-budget to natural-prompt plan runs`

### 做了什么

- 将现有 `benchmarks/actual_budget/` 升级为 schema v2。每个 main、brand、theme Suite
  先创建独立 Plan Run；Plan 成功后，benchmark 编排器显式 PATCH Conversation 为 Default，
  再提交实施轮次。Plan 与 Default 都把对应设计 Skill 作为 Run 元数据激活。
- 重写所有用户消息，只保留产品目标、业务约束和验收要求；删除用户消息中的 Skill 名、工具名、
  参数 Schema、并发指令和能力清单。prepare 阶段会扫描全部静态及动态用户消息，命中内部词汇
  时直接失败。
- Plan 开始前持久化 Git HEAD 与完整 porcelain 状态，完成后同时核对 Git 状态和
  WorkspacePatch 数量。原始证据增加 Run mode、协议版本、Schema hash、精确 WorkspacePatch
  和工具 start/finish 事件。
- 评分增加自然用户消息、Plan→Default 顺序、Plan 零修改、计划结构、协议 v3、Schema 稳定和
  真实并发批次硬门槛；并发峰值及不同路径 edit 重叠来自持久化事件，不通过 Prompt 提示模型。
- 根据用户明确授权，OpenCode Go 返回 HTTP 500 时只重启当前逻辑 Plan 或实施轮次，最多额外
  三次；每个失败段、重启目标和重试序号写入运行状态及证据。PowerShell 版本继续从运行环境
  动态读取并写入 manifest。

### 为什么

长程任务应检验模型是否根据稳定系统契约和 ToolSpec 自主选择工具、组织依赖和利用并发，而不是
检验它能否照抄用户消息里的工具教程。独立 Plan Run 同时让只读边界、稳定前缀和执行模式快照在
真实大型仓库中可验证。HTTP 500 重启是供应商瞬时故障策略，不应扩大为其他错误的通用 fallback。

### 删除

- 删除 Prompt 中的 `frontend-design`、`brand-guidelines`、`theme-factory` 调用说明以及
  `Skill 指定`等能力暴露文案。
- 删除同一个 Default Run 内“先规划再实施”的混合模式。
- 删除 `--allow-provider-restart` 及“人工允许一次”的旧重启分支，不保留新旧重试双轨。

### 验证

- Actual Budget benchmark harness：25 passed。
- Agent Runtime benchmark harness：5 passed。
- Plan Mode、Conversation API、Run Supervisor：13 passed，1 个第三方弃用警告。
- Ruff：通过；Python 编译检查：通过。
- 所有 `benchmarks/actual_budget/*.py` 均少于 600 行；最大文件 `runtime.py` 为 551 行，
  仍保持单一的长程 Run 编排职责，没有为了行数机械拆分。
- 真实 Actual Budget API 长程 Run 将在本提交后使用新的 run-id 执行，并在独立验收提交中记录。

## 10. `refactor(architecture): align feature and runtime boundaries`

### 做了什么

- 将后台任务 Registry 和 `RuntimeTask` ORM 从 Chat Run 领域迁到独立的
  `features/tasks/`；表名、字段、Run API 和任务行为保持不变。
- 将 RAG 启停编排迁到 `features/rag/runtime.py`，将 Workspace HTTP 路由迁到项目领域，
  将跨功能的系统文件管理器调用迁到 `core/os_integration.py`。
- 更新应用装配、测试和模型元数据注册；底层 `runtime/` 只保留可复用的工具、进程和工作区
  原语。

### 为什么

项目级常驻任务不能继续依附单个 Chat Run，RAG 生命周期和 FastAPI 路由也不应由通用
Runtime 所有。先做不改变行为的领域整理，可以让后续 detached service 和事件接口落在稳定
边界内，而不是继续向旧目录堆逻辑。

### 删除

- 删除空的 `features/chat/tasks` 包和旧 import 路径。
- 不增加兼容转发模块或旧路径 facade。
- 不按文件行数拆分职责仍然单一的模块。

### 验证

- 结构移动前稳定前缀基线：2 passed；移动后稳定前缀、RAG Runtime、后台任务和输出 API：
  14 passed。
- Ruff：通过；Python compileall：通过。
- 本阶段没有修改 `prompts.py`、ToolSpec 或工具协议，v3 stable-prefix 输入字节保持不变。

## 11. `refactor(config): replace global rag environment prefix`

### 做了什么

- 删除 Settings 的全局 `RAG_` 前缀，按实际所有权迁移为 `RAG_`、`AGENT_`、`SHELL_`、
  `LOCAL_`、`WEB_` 和通用应用配置六类命名。
- RAG 检索、Embedding、Reranker、Docling 与 Jieba 保留 `RAG_`；Agent Run、工具预算和
  Context 策略使用 `AGENT_`；Shell 与本地推理分别使用 `SHELL_`、`LOCAL_`。
- 同步更新后端字段名、测试、脚本、Benchmark、公开启动脚本和 `.env.example`。本机被忽略的
  `.env` 只替换键名，原值、注释和顺序保持不变且未写入 Git。
- 增加旧名称启动检查，错误会列出精确的新名称；不读取旧值，也不提供兼容 alias。

### 为什么

全局 `RAG_` 把 Agent 调度、Shell、Web、安全、认证和文件限制错误地归入检索领域，既模糊
配置所有权，也使后续 detached service 和 Context 改造继续扩散错误命名。一次硬切换能让
配置边界与代码领域一致，并避免长期保留双轨。

### 删除

- 删除 `SettingsConfigDict(env_prefix="RAG_")`。
- 删除旧内部字段名和旧环境变量引用，不保留 fallback、自动迁移读取或兼容属性。
- 没有修改 Prompt、ToolSpec、协议版本或稳定前缀组成。

### 验证

- 配置、Plan stable-prefix、Context stable-prefix、Run Supervisor 与 PowerShell 定向测试：
  34 passed，26.58 秒。
- RAG Runtime、Retrieval、文件 API、Vector Store 与 Conversation API：27 passed，
  1 个第三方弃用警告，8.56 秒。
- Ruff、Python compileall 与 `git diff --check`：通过。
- 本机 `.env` 已确认不存在废弃键名；Settings 使用现有配置成功加载并保持 Run/Shell 默认
  并发均为 4。

## 12. `refactor(agent): cut over to stable tool protocol v4`

### 做了什么

- 将工具协议一次性切换到 v4，并增加数据库 cutover：服务启动时只取消仍活跃的 v3 及更早
  Run，历史完成记录原样保留。
- 固定第一条 system message 与按名称排序 ToolSpec 组成的稳定前缀；新增 workspace + Web
  基线快照哈希，后续业务阶段不得修改该哈希。
- Shell、项目级 task status/cancel 与 Web Schema 始终暴露，不再因权限文件或 provider
  可用性动态增删。Shell 权限文件无效时由执行策略返回 `CAPABILITY_UNAVAILABLE`，不会落入
  AllowAll。
- Shell `timeout_seconds` 改为可空且默认无进程总时限；显式正数仍作为真实进程时限。
- 压缩动态 Tool Runtime 提示，只保留单轮批次上限；删除强制先调用
  `inspect_repository`、Run 最多 1024 次的提示和重复的 Shell/修改说明。

### 为什么

稳定前缀应描述长期不变的行为契约，运行模式、权限和服务配置只能在其后动态表达。通过一次
明确的 v4 切换统一 Schema，后续 detached service、Run 等待和 Context 改造可以只改变
执行状态，不再降低 provider cache 命中率。工具总预算是服务端硬约束，不需要用 1024 次
大数字占用 Prompt 或诱导模型拉长任务。

### 删除

- 删除 `ToolRegistry.definitions(remaining_budget=...)` 及 Runtime/FakeRuntime 的对应死参数；
  工具预算继续在已生成调用的确定性计划阶段执行。
- 删除 `chat_workspace_tools(shell_enabled=...)` 分支及所有调用点，移除动态 Shell Schema。
- 删除动态 Prompt 中的“先扫描仓库”、源码修改流程、Shell 教程和 1024 次 Run 预算重复文案。
- 不保留 v3 checkpoint、v3 活跃 Run 恢复或旧 Schema 双轨。

### 验证

- Prompt、工具、Plan、协议迁移、Conversation API、PowerShell、Command Executor、
  Tool Loop/Stop 与 Actual Budget harness：135 passed，1 个第三方弃用警告，45.70 秒。
- v4 canonical prefix、Default/Plan/网络配置稳定性、无默认 Shell 总时限和无效权限拒绝：
  4 passed，3.76 秒。
- Shell 权限、Skills、Workspace Revert 与真实 PowerShell 工作流：80 passed，
  1 个第三方弃用警告，27.73 秒。
- Ruff、Python compileall 与 `git diff --check`：通过。

## 13. `feat(shell): yield foreground work and detach resident services`

### 做了什么

- 新增 `SHELL_FOREGROUND_YIELD_SECONDS=25` 与 `SHELL_DETACHED_PARALLELISM=3`；detached 槽位
  必须小于全局 Shell 进程上限，从默认 4 个进程中确定性保留至少 1 个前台槽。
- 普通前台 Shell 超过 25 秒后不终止、不重启进程，而是返回 `shell_join` task；原进程继续
  持有只读/写入一致性锁，写命令继续完成精确的 Run 审计。
- `background=true` 改为显式 `detached_service`：工具只在 OS 进程成功创建后返回 PID 与
  task_id，随后释放工作区锁；服务独立可取消，并明确排除在 Run 审计、checkpoint 和
  rollback 之外。
- Task 工具授权从同一 Conversation 扩展为同一 Project，允许后续 Run 查询或取消常驻服务；
  其他项目仍返回 `TASK_NOT_FOUND`。
- 在稳定前缀之后的动态 Runtime 消息说明 25 秒让出、join 依赖和 detached 回滚边界；
  v4 第一条 system message、ToolSpec 与 canonical hash 均未变化。

### 为什么

进程总时限、前台交互等待和常驻服务生命周期是三个不同问题。普通长任务需要保留一致性与
审计，只让出模型/Run 的等待；显式服务器则需要在启动后允许继续编辑，并脱离单个 Run 的
回滚语义。分别建模可以避免把所有超时命令都误变成不受审计的后台进程。

### 删除

- 删除 detached Shell 的全生命周期 workspace lock 和 WorkspaceMutationRecorder。
- 删除后台任务仅限同一 Conversation 的句柄授权。
- 不增加超时重启、重复 spawn、轮询列表工具或旧 background 行为兼容分支。

### 验证

- Runtime Task、PowerShell、Chat、ToolContext、配置、Plan、Workspace Revert 与 v4 prefix
  定向测试：93 passed，36.29 秒。
- 验证 detached 在 spawn 后释放锁且无 WorkspacePatch、foreground yield 保持锁并在同一
  task 完成、跨 Conversation 同 Project 可查询、跨 Project 隔离，以及 4/3 槽位约束。
- Ruff、Python compileall 与 `git diff --check`：通过。

## 14. `feat(runs): resume runs after join-required tasks`

### 做了什么

- 增加 `waiting_task` Run 状态。普通 Shell 超过 25 秒让出后，如果模型已没有可独立推进的
  工具步骤，Run 会保存完整工具检查点并释放 Run Supervisor 槽位。
- `shell_join` 任务进入终态后，Task Registry 只在同一 Run 已没有其他活动 join 任务时将
  Run 重新排队；完成发生在 Run 落入等待状态之前的竞争窗口会在提交后再次检查。
- 恢复后的 Run 从原工具检查点继续，模型可读取同一个 task_id 的最终状态，不重启命令，也
  不接受等待期间创建同一 Conversation 的第二个 Run。
- 取消等待中的 Run 会终止它的普通 join 任务并保持 Run 终态；显式 detached service
  仍是项目级独立服务，不随原 Run 取消。
- 服务重启会先把无法延续的进程任务标为 interrupted，再把 `waiting_task` Run 排队，使其
  从检查点读取真实中断状态并继续。
- 前端将 `waiting_task` 视为活动状态并显示等待原因，避免在后端拒绝之前误开放发送入口。
- 新增 SQLite 唯一索引迁移，把 `waiting_task` 纳入 Conversation 活动 Run 约束。

### 为什么

仅让 Shell handler 返回 task_id 并没有释放会话运行槽：模型若提前结束，Run 还会被错误地
标成成功。独立的等待状态把进程生命周期与模型推理生命周期分开，同时保留原命令的一致性锁、
审计归属和确定性恢复语义。

### 删除

- 不增加定时轮询器、第二套 Run Worker、命令重启或 task 状态自动伪造。
- 不把 detached service 重新绑定到 Run rollback，也不为旧索引保留兼容分支。
- 第一条 system message、ToolSpec、工具协议版本和稳定前缀内容均未修改。

### 验证

- Runtime Task、Run Supervisor、恢复/取消和索引迁移：30 passed，14.54 秒。
- Plan 与 canonical stable-prefix 快照：4 passed，6.24 秒；基线哈希保持
  `1c235f89a6f85a6859d87ca9258ba3700debdf77df7d1bd50ca79429cff2404e`。
- Chat、Conversation API 与 Plan 相关测试：30 passed，1 个第三方弃用警告，11.61 秒。
- 前端 RunDisclosure/ChatPanel：22 passed；TypeScript + Vite production build：通过。
- Ruff 与 `git diff --check`：通过。

## 15. `feat(tasks): expose project runtime task control`

### 做了什么

- 将 Runtime Task HTTP 边界迁入 `features/tasks/router.py`，新增项目级列表、取消和完整输出
  API；列表返回所属 Run、Conversation、任务类型、PID、PowerShell 版本和执行状态。
- 项目任务列表按最新优先且最多返回 50 条，可显式请求 1–100 条；跨项目任务句柄统一返回
  404，归档项目不再暴露任务。
- 在项目顶栏新增统一任务面板，集中展示普通 `shell_join` 和 `detached_service`，支持跳回来源
  Conversation、下载输出和取消活动任务。
- 活动任务每 1.5 秒刷新，非活动状态降至 10 秒；该轮询只读取本地项目任务 API，不产生模型
  调用或 `task_status` 工具调用。

### 为什么

常驻服务已经脱离原 Run 生命周期，把控制入口嵌在某条历史消息中会导致后续 Conversation
难以发现和管理。项目是其真实作用域，因此 API、权限检查和 UI 都应以 Project 为边界；普通
join 任务也统一显示，但仍由等待中的 Run 自动恢复。

### 删除

- 删除 `/runs/{run_id}/tasks`、Run 级取消和 Run 级输出三个旧接口，不保留兼容路由。
- 删除 Chat API 中的 Runtime Task schema/presenter 和每个 RunDisclosure 内的任务列表。
- 删除 `frontend/src/features/chat/RuntimeTasks.tsx` 及旧 API client 方法、对应低价值重复测试。
- 第一条 system message、ToolSpec、协议版本和稳定前缀均未修改。

### 验证

- 项目任务 API、输出隔离、旧接口移除、Runtime Task、Chat 与 Plan：37 passed，
  1 个第三方弃用警告，13.33 秒。
- ProjectTasks、RunDisclosure、ChatPanel 与 App 前端测试：36 passed，4.35 秒。
- TypeScript + Vite production build、ESLint、Knip、Ruff、Python compileall 与
  `git diff --check`：通过。

## 16. `refactor(runtime): remove model guard and clarify shell ownership`

### 做了什么

- 删除 `GoalProgressGuard` 的二次模型审查。工具调用现在保持主流 Agent 的直接循环：
  主模型生成调用后只经过 Schema、Skill allowlist、Doom Loop、权限/Plan preflight 和执行
  策略，不再为占位词或第二次相同调用额外请求一次模型。
- 保留确定性的第三次重复调用 Doom Loop 策略；参数错误、权限、路径版本和任务句柄仍由各自
  的确定性边界拒绝。
- 修复上一阶段发现的 Shell 审计所有权缺陷：`ToolExecutionProfile` 现在明确声明访问锁与
  修改审计由 Runtime 还是 handler 持有。Shell 的 profile 参与统一批次兼容性判断，但其
  跨 25 秒让出边界的锁和审计只由 Shell handler 延续。
- `WorkspaceMutationRecorder` 从通用 `ToolContext` 移除，通过构建 Shell ToolSpec 时注入；
  `ToolContext` 恢复为纯编排身份与 preflight 状态。
- 增加长写 Shell 让出后的精确审计测试，确认同一 ToolExecution 只产生一条目标文件 Patch。

### 为什么

额外的模型守卫会增加延迟、成本和新的 500/解析失败面，且它本身无法比负责生成调用的主模型
提供更强的确定性保证。明显占位调用应由稳定行为契约预防，真实重复失控由计数策略阻断。
同时，长 Shell 的审计跨越 handler 返回点，必须只有一个明确所有者，否则通用 Runtime 与
后台任务可能重复记录同一修改。

### 删除

- 删除 `features/chat/runs/goal_guard.py`、全部 Goal Guard 单测、`repeatable` ToolSpec 字段
  和仅供该守卫使用的 `GUARD_EVALUATION_FAILED`。
- 删除 Runtime 向 `ToolContext` 注入 Mutation Recorder 的路径。
- 不增加备用审核模型、规则关键词黑名单或 guard 失败 fallback。
- 第一条 system message、ToolSpec 定义输出、协议版本和稳定前缀均未修改。

### 验证

- Chat、Plan、Skills、审批、错误调用、Runtime Task 与 PowerShell：95 passed，
  1 个第三方弃用警告，36.64 秒。
- Tool Loop、代码工具、Mutation Recorder 与 PowerShell/Shell 并发：78 passed，
  29.99 秒。
- 新增长写 Shell 单审计回归在 Runtime Task 套件中通过；Ruff：通过。

## 17. `refactor(tools): remove stale run result memo`

### 做了什么

- 删除 Run 内 ToolResult memo。相同参数的读取调用现在每次经过真实 handler、对应工作区锁
  和服务权限边界，始终观察调用时的一致视图。
- 简化工具计划、批次执行和预算：每次模型生成并实际执行的工具调用都消耗一次预算，不再因
  memo 命中豁免；兼容批次仍按 `ToolExecutionProfile` 并发并保持原始结果顺序。
- 删除 read_file 子区间投影、相邻范围拼接、依赖路径失效、旧 Context Epoch 缓存回执和
  “缓存命中”事件伪执行。
- 增加重复读取回归：同一 Run 的相同 read_file 参数执行两次 handler、得到两个实时版本并
  消耗两次预算。

### 为什么

Run memo 只能观察本 Run 的修改，无法在另一个并发 Run 或外部编辑器修改文件后可靠失效，
会违反本轮并发架构要求的一致视图。为省少量本地读取而维护投影、深拷贝、依赖失效、
Context Epoch 分支和预算特殊情况，复杂度与正确性风险明显高于收益。Provider Prompt Cache
是另一层机制，仍由稳定前缀和真实 usage 统计完整保留。

### 删除

- 删除 `runtime/tools/memo.py`、`test_tool_memo.py`、`ToolCacheScope`、
  `cache_scope/cache_resolver/cache_aggregator/cache_paths`。
- 删除 BatchInvocation 的 cache 元数据、旧 Epoch 短回执、缓存事件字段和所有缓存专用投影
  测试。
- 不增加 mtime 缓存、跨 Run 失效总线或读取结果 fallback。
- ToolSpec 的模型可见名称、描述、JSON Schema、第一条 system message 与 v4 稳定前缀均
  未改变。

### 验证

- Tool Loop/Stop、错误调用、代码工具、Workspace Workflow、Context Epoch 与迁移：
  51 passed，10.10 秒。
- Chat、Plan、Skills、审批/取消、任务输出、Workspace Revert 与 Runtime Task：
  84 passed，1 个第三方弃用警告，17.70 秒。
- Ruff：通过；Plan 套件继续验证 canonical stable-prefix 哈希未变化。

## 18. `refactor(context): migrate lean tool checkpoints`

### 做了什么

- 将内部工具循环 checkpoint 从 v4 升级为 v5，并通过一次性数据库迁移删除已经失效的
  `guard_reviews` 与 `prior_epoch_read_notice_epoch` 状态。
- 新写入的 `ToolLoopState` 不再序列化这两个字段；审批和 `waiting_task` Run 恢复时直接按
  v5 严格校验，不在反序列化路径保留旧字段兼容分支。
- 迁移原地保留 pending calls、审批 preflight、usage、Skill 和 Context Epoch 等仍然有效
  的状态，只删除已不存在功能的私有元数据。

### 为什么

模型守卫和 Run 级结果 memo 已删除，但它们的状态字段仍会进入每次 checkpoint，既浪费空间，
也让恢复契约继续依赖已不存在的功能。直接删字段会使当前 v4 审批/后台等待 Run 恢复失败，
因此需要明确的一次性数据迁移，而不是长期 fallback。

### 删除

- 删除 `ToolLoopState.guard_reviews` 和 `prior_epoch_read_notice_epoch`。
- 不保留接受 v4/v5 两套 checkpoint 的运行时分支；迁移完成后只有 v5。
- Tool Protocol 仍为 v4；第一条 system message、ToolSpec 和 canonical stable-prefix 均未修改。

### 验证

- Tool Protocol/Checkpoint 迁移、Chat 恢复、审批并发和 Context Compaction：
  34 passed，12.99 秒。
- Ruff 与 `git diff --check`：通过。

## 19. `feat(context): surface active detached services`

### 做了什么

- 在新 Run 组装上下文时查询同一 Project 下仍处于 queued/running 的 `detached_service`，
  以有界结构化快照追加到第一条 system message 之后。
- 快照只包含真实 `task_id`、状态、PID 和动态探测到的 PowerShell 版本；普通
  `shell_join` 不进入快照，仍只由所属 Run 自动等待和恢复。
- 明确告诉模型快照不是持续状态流：只有当前任务确实依赖服务或用户要求管理时才调用
  `task_status`/`task_cancel`，不得为了观察进度反复轮询。
- Context Preview 与真实 Run 共用同一上下文组装路径，因此动态快照的 token 会进入预算，
  不会出现预览少算、执行超额。

### 为什么

detached service 属于 Project 而非历史 Run。后续新 Run 如果完全不知道已有服务，模型容易
重复启动服务或靠猜测、搜索和轮询恢复状态；把项目运行态一次性放在稳定前缀之后，可以让模型
在首次工具调用前获得必要事实，同时不让用户 prompt 暴露工具能力。

### 删除

- 不增加周期性模型轮询、任务状态事件注入或自动重试。
- 不把 `shell_join`、命令正文、输出内容或 Conversation 历史复制进动态快照。
- 第一条 system message、ToolSpec、协议版本和 canonical stable-prefix 均未修改。

### 验证

- Chat、Plan、Context Compaction 与 Runtime Task：48 passed，12.30 秒。
- canonical stable-prefix 快照继续保持
  `1c235f89a6f85a6859d87ca9258ba3700debdf77df7d1bd50ca79429cff2404e`。
- Ruff、Python compileall 与 `git diff --check`：通过。

## 20. `chore(runtime): remove stale contracts and align architecture`

### 做了什么

- 清理测试用 Fake ToolSpec 中已删除的 cache resolver/aggregator/scope 字段和未使用的 effect
  覆盖参数，测试桩只模拟当前 ToolSpec 真正需要的契约。
- 修复旧 `benchmarks/tool_runtime/` 仍请求已删除 Run 级任务路由的问题，统一改用项目级
  Runtime Task API。
- 将前端 ConversationRun fixture 的协议版本从历史 v2 更新为当前 v4，并删除只用于证明旧
  `/runs/{id}/tasks` 路由不存在的低价值断言。
- 更新 `ARCHITECTURE.md`，明确无 Run 级读取 memo、`waiting_task` 释放执行槽、detached
  动态快照、项目 UI 非模型轮询，以及内部 checkpoint v5 与工具协议 v4 的职责区别。
- 复核生产文件大小：Backend Python 无单文件超过 600 行；Frontend `shared/types.ts`
  为单一 API 合同目录且仅 620 行，拆分会迫使跨领域组件引入多个纯声明文件，本阶段保留。

### 为什么

旧测试桩和旧 benchmark 路由会让已经删除的实现继续像“隐形兼容层”一样存在，也会导致最终
验收前的静态搜索给出错误信号。架构文档必须描述当前真实所有权，尤其要区分 Provider Prompt
Cache、已经删除的 Tool Result memo、工具协议版本和内部 checkpoint 版本。

### 删除

- 删除 Fake ToolSpec 的 `cache_scope/cache_resolver/cache_aggregator` 和未使用的 `effect`
  参数。
- 删除旧 Run Task 路由的兼容性断言，不恢复旧路由。
- 不为了机械满足 600 行把纯 TypeScript API 合同拆成互相转发的 barrel 文件。

### 验证

- Tool Loop/Stop、项目任务输出 API 与旧 benchmark harness：30 passed，1 个第三方弃用
  警告，6.00 秒。命令显式选择 `benchmarks/tool_runtime/tests/test_benchmark.py`，不从仓库
  根错误收集其独立工作区 fixture 内的示例测试。
- ChatPanel、ContextPanel 与 RunDisclosure：27 passed，3.78 秒。
- Frontend Knip、ESLint、TypeScript + Vite production build：通过；构建仅保留既有
  Mermaid 大 chunk 提示。
- Ruff、Python compileall、`git diff --check` 及旧 cache/Run Task/protocol-v2 fixture
  静态搜索：通过。

## 21. `test(agent): align actual budget with runtime v4`

### 做了什么

- 将 `actual_budget` benchmark 自身的 manifest/state/evidence Schema 硬切到 v3；工具协议仍为
  v4。旧 benchmark state 会明确拒绝恢复，要求新建 run-id。
- 保持所有自然用户 Prompt 原文不变，继续由 manifest 检查禁止 Skill、工具名、Schema、
  并发指令和能力清单；Plan/Default 与设计能力只通过 Run 元数据表达。
- 证据新增 Runtime Task、Tool `error_code`、真实 PowerShell 版本和控制器状态采样；删除已经
  不存在的 Tool Result cache-hit 统计，Provider Prompt Cache usage 统计继续保留。
- 主长任务新增硬门槛：无无关 Web 调用、无参数/未读资源/虚假句柄/无进展错误、只观察到
  PowerShell 7.6.3、普通前台长命令实际产生 `shell_join` 且 Run 出现 `waiting_task`，并继续
  要求真实工具并发、Plan 零修改、稳定前缀和协议 v4。
- Manifest 不再写死并发配置：prepare 前严格读取并校验 Run/Tool/本地推理/Shell 为
  4/4/1/4、detached 为 3、前台让出为 25 秒；任一不符直接失败。
- detached service 作为可选观测记录，不通过用户 Prompt 强迫模型调用；实际页面启动需求可由
  Agent 自行选择正确执行语义。
- 扩展 OpenCode Go 500 判定到 SDK/HTTP 常见的四种明确格式，每个逻辑操作仍最多额外重启
  三次，其他错误不重试。

### 为什么

长任务需要验证新架构是否在自然目标下被正确使用，而不是把“调用哪些工具、怎样并发、怎样
转后台”写进用户消息后制造答案。运行器可以在模型不可见的验收层观察并发、等待、任务和失败
码，从而同时验证行为预规范、调度与审计边界。

### 删除

- 删除 Runtime Tool Error 中已无任何生产引用的 `OFF_GOAL_ACTION`。
- 删除 Actual Budget 证据与报告中的 `cache_hit/cache_hits` Tool Result memo 残留。
- 不增加 500 以外的重试、Provider 替换、模型替换或失败 fallback。

### 验证

- Actual Budget manifest、Prompt 防泄露、Plan/Default、500 重启、运行配置、Context/L3 与
  新架构评分 harness：30 passed，1.04 秒。
- 参数失败、Plan、Runtime Task、Chat、Context Compaction 与 Tool Protocol 迁移：
  60 passed，19.52 秒；canonical stable-prefix 仍为
  `1c235f89a6f85a6859d87ca9258ba3700debdf77df7d1bd50ca79429cff2404e`。
- Ruff、Python compileall 与 `git diff --check`：通过。
- 按用户要求，本阶段未执行真实 API、Actual Budget 外部 worktree、本地模型或 Playwright。

## 22. `test(benchmarks): isolate harness test packages`

### 做了什么

- 将 `actual_budget`、`agent_runtime` 和 `tool_runtime` 的 `tests/` 目录声明为独立 Python
  package，使三个同名 `test_benchmark.py` 在一次 Pytest 进程中拥有不同模块名。

### 为什么

三个 harness 各自运行时都能通过，但合并收集时 Pytest 会把它们都导入为顶层
`test_benchmark`，导致 import-file-mismatch 并在执行任何测试前退出。明确 package 边界是
正确模块结构，不应靠拆成三条命令掩盖。

### 删除

- 不增加 Pytest import-mode 特例、动态清理 `sys.modules` 或命令级 workaround。

### 验证

- Backend 与三个 benchmark harness 在同一 Pytest 进程：524 passed，1 个第三方弃用警告，
  112.85 秒。
- Frontend 全量：24 files、102 tests passed，8.13 秒；TypeScript + Vite production
  build、ESLint、Knip：通过。构建仅保留既有 Mermaid 大 chunk 提示。
- Ruff、Python compileall 与 `git diff --check`：通过。
- 未运行真实 API、Actual Budget 外部 worktree、本地模型或 Playwright。

## 23. `fix(benchmark): keep actual budget dependencies on its target drive`

### 做了什么

- Actual Budget 每个 CLI 阶段现在都在访问 worktree 前配置统一依赖环境，将 Corepack、Yarn、
  npm、Playwright 浏览器、XDG cache 和进程临时目录固定到显式 benchmark base 下的
  `_cache`。
- 缓存路径必须位于 `benchmarks/actual-budget`，越界路径直接拒绝；prepare、run、resume、
  report 和 cleanup 使用同一规则。

### 为什么

首次真实 prepare 虽然使用默认外部目录，但 Yarn 全局 cache 仍位于 C 盘，第三个 worktree
复制依赖时触发 `ENOSPC`。只把 worktree 切到 D 盘不足以满足“不往 C 盘安装”，依赖管理器和
浏览器二进制也必须继承同一 D 盘边界。

### 删除

- 已通过受限 cleanup 删除本次失败且未完成的
  `actual-budget-20260728T172123Z-061a64c1`，没有删除共享用户缓存或其他 benchmark。
- 不增加磁盘不足后的自动换盘、自动清理用户目录或隐式 fallback。

### 验证

- Actual Budget 路径、清理、依赖缓存边界及全部 harness：31 passed，1.19 秒。
- Ruff 与 `git diff --check`：通过。

## 24. `fix(benchmark): share actual budget dependency storage`

### 做了什么

- Yarn 依赖改为 D 盘共享 global cache，并使用 `hardlinks-global` node-modules 模式；三个
  worktree 保留独立目录和安装状态，相同包内容通过同卷硬链接共享物理存储。
- 每个 worktree 安装成功后删除可再生的本地 `.yarn/cache` zip，保留 Yarn runtime、
  `.gitignore` 和其他仓库文件。
- prepare 在 manifest 生成前中断时可以使用同一个 run-id 恢复，但恢复前必须验证固定仓库
  URL/tag/SHA、source 路径、三个 worktree 路径与 HEAD、AGENTS.md 大小和 sha256。

### 为什么

当前新 run 的三个 `node_modules` 各约 1.69 GB，本地 Yarn cache 各约 0.37 GB；此外 D 盘
还保留七个旧 run，所以 base 目录累计达到几十 GB。仅共享下载缓存不能解决 node-modules
物理复制，必须使用 Yarn 的同卷全局硬链接存储。

### 删除

- 本阶段只会删除当前 run 中可重新生成的 node_modules/本地 Yarn archive，不删除旧 run、
  Git worktree、证据、模型输出或用户文件。
- 不把三个 Suite 合并到同一可写 worktree，也不增加网络下载 fallback。
- 用户随后确认历史 run 无需保留；通过受限 cleanup 精确删除 7 个旧 run，D 盘可用空间从
  约 89.6 GB 增至约 126.0 GB，释放约 36.4 GB。当前 run 和共享 `_cache` 未删除。

### 验证

- Actual Budget 工作区校验、恢复、共享缓存、archive 清理及全部 harness：
  33 passed，1.27 秒。
- Ruff 与 `git diff --check`：通过。

## 25. `perf(benchmark): install actual budget suites lazily`

### 做了什么

- prepare 只创建并验证固定 worktree、manifest 和运行配置，不再串行安装三个 Suite。
- `run/resume --suite` 在对应 Suite 第一次执行前安装该 worktree；`all` 也按
  main → brand → theme 顺序，在前一 Suite 真正结束后才物化下一份依赖。
- 每个 Suite 安装成功立即将状态写入 workspace.json；Chromium 作为 main 的独立可恢复步骤，
  网络中断后不会重装已完成的 Yarn 依赖。
- 安装前后比较 Git porcelain 状态，允许恢复已有产品改动，但拒绝依赖安装新增 tracked 改动。

### 为什么

真实 prepare 一次性安装三个完整 worktree，用户在看到第一个模型 Run 前需要等待十多分钟，
而 brand/theme 往往要到主长任务数小时后才使用。延迟安装缩短启动路径，也避免未运行 Suite
占用 node_modules 空间。

### 删除

- 删除 manifest 中会很快过期的静态 dependencies 快照，改为
  `dependency_installation=lazy_per_suite`；真实安装状态只由 workspace.json 持有。
- 不共享可写 node_modules 目录，不让辅助 Suite 解析到 main worktree 的源码。

### 验证

- Actual Budget prepare/resume、延迟安装、Chromium 独立状态及全部 harness：
  34 passed，2.99 秒。
- Ruff 与 `git diff --check`：通过。

## 26. `perf(benchmark): overlap browser setup with the plan run`

### 做了什么

- main 的 D 盘 Chromium 安装从依赖步骤拆出，与真实只读 Plan Run 同时执行。
- Plan 成功后、Conversation 切换到 Default 之前才等待浏览器安装；因此实施 Run 和后续
  Playwright 不会观察到缺失浏览器。
- Yarn main 依赖与浏览器版本分别持久化。Chromium CDN 失败时 Plan 仍保留，resume 跳过
  Yarn 和 Plan，只重试浏览器。

### 为什么

当前 main 的 Yarn 依赖和 Playwright CLI 已可用，启动延迟来自 Chromium CDN。浏览器下载
与仓库只读调查没有数据依赖，串行等待没有收益。

### 删除

- 删除“安装完整 main 依赖后必须同步等待 Chromium，才能启动任何模型 Run”的串行路径。
- 不允许 Default 在浏览器失败后继续，不更换 CDN 或使用系统盘浏览器 fallback。

### 验证

- Actual Budget harness：35 passed，1.58 秒。
- Ruff 与 `git diff --check`：通过。

## 27. `refactor(agent): remove redundant repository tools and expose authoritative cwd`

### 做了什么

- 从模型工具注册表删除 `inspect_repository` 和 `git_diff`，同时删除对应输入模型、处理器及
  `WorkspaceReader.inspect()` 的清单扫描死代码；底层 `GitReader` 继续供工作区变更、检查点
  和回滚链路使用。
- 每个新 Run、恢复 Run、上下文预览和压缩预算使用同一权威绝对工作区根目录，并把它作为
  独立系统消息交给模型；相对文件路径和 Shell cwd 明确以该根目录为基准。
- Shell 执行结果直接记录执行器实际使用的绝对 cwd；即时完成、长任务终态和主动任务通知
  不再向模型返回 `.`。执行器在命令启动时确定 cwd，避免完成后重新猜测或解析路径。
- 全链路验收提示和评分从专用 diff 工具改为真实 Shell `git diff --`，仍要求模型在交付前
  完成代码审查。

### 为什么

这两个工具与现有 Shell 能力重复，增加工具 Schema 和选择分支；其中仓库检查只返回目录名，
无法告诉模型真实盘符，已经导致模型把 `D:\\ttt` 猜成 `C:\\ttt`。工作区身份属于 Harness
已知事实，应在 Run 初始上下文一次性提供，而不是让模型调用工具或通过项目名推断。

### 静态前缀

- “稳定”是运行时边界，不是跨版本源码冻结：同一 Run 的续跑、恢复、压缩和动态事件不得
  改写其前缀；版本发布可以有意修改固定 Prompt 或 ToolSpec，并同步更新新 Run 使用的规范
  快照。协议版本只表达线格式兼容性，不要求每次描述文字调整都升级。
- 基础首条系统消息保持不变；工作区消息位于其后，现有 `stable_prefix_hash` 仍只由首条系统
  消息和工具定义计算。
- 删除工具会使新版本的新 Run 使用新的规范化工具 Schema Hash；同一版本内的 Run、恢复、
  压缩和预览使用一致工具集合与工作区消息，不在运行中修改静态前缀。

### 验证

- 工具注册、Plan 模式、聊天恢复、真实 PowerShell 与工作流定向测试：75 passed。
- 回滚、上下文生成和 Shell 长任务回归：64 passed。
- 后端全量测试：553 passed，1 条既有 Starlette/httpx 弃用警告。
- 全仓 Ruff、Python compileall 与 `git diff --check`：通过。
