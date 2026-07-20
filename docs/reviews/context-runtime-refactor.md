# 上下文系统与工具运行时重构实施记录

## 文档目的

本文档是本次重构的唯一实施审阅记录。每个阶段完成后记录目标、实际修改、设计理由、验证结果、发现并修复的问题、计划偏差和下一阶段门禁；未更新本记录前不进入下一阶段。

## 已确认约束

- 上下文采用 L0 Artifact、L1 Micro-compaction、L2 Run Handoff、L3 Generation Compaction 四层机制。
- L3 在 82% 触发，提交后的实际上下文必须不高于 30%，硬限制为 92%。
- 动态原始对话尾部从最近 2 轮开始，在 16K 内最多扩展到 6 轮。
- 工具调用计数只统计实际 `ToolExecution`，不为 Receipt、Handoff 或压缩生成虚拟调用。
- 不保留旧模块、旧配置或旧上下文格式的运行时兼容层。
- 不增加静默重试、降级或兜底；不能保证正确性的操作明确失败。
- 受影响生产文件不得超过 600 行，编排模块以 400–450 行为目标。

## 阶段 0：基线锁定

### 目标

在不修改现有业务行为的前提下记录可复现基线，确保后续问题能够区分为既有问题或重构回归。

### 实际修改

- 新建本实施记录。
- 将当前工作区中的全部已修改文件视为重构输入，不执行 reset、checkout 或覆盖。
- 使用项目自身 `.venv` 和前端依赖执行基线检查。

### 理由

此前一次失败的测试命令使用了错误解释器且引用了不存在的测试文件，不能作为项目故障依据；本次只采用仓库 README 指定的虚拟环境和真实测试清单。

### 结果

- 后端全量：`320 passed`。
- 上下文、工具、历史和 API 定向测试：`50 passed`。
- 前端全量：`22 files / 76 tests passed`。
- Ruff：`All checks passed`。
- 已知外部警告：FastAPI TestClient 引用了 Starlette 的 httpx 兼容层弃用提示，不属于上下文链路行为故障。

### 已确认的既有问题

- 工具 Token 只统计 Tool Result 文本，遗漏 Assistant 工具参数。
- 工具循环在 68% 水位直接将旧结果转成薄 Receipt，且可能静默淘汰完整组。
- 运行结束后 `tool_current_tokens` 从预算中消失，跨轮只重建有限 Receipt。
- Generation 压缩触发后只验证低于 82%，没有验证达到 30% 目标。
- `search_code` 的路径 schema 看似允许文件，处理器却强制绑定目录；缓存键也缺少部分查询参数。
- UI 的“最近对话”只反映当前历史打包结果，未覆盖当前 Generation 中全部实际上下文。
- Chat API 路由互相导入，`chat` 与 `runtime` 目录均存在大量同层文件。
- Fork 会复制 Execution 记录但没有完整复制并重映射 Artifact；旧上下文 hash 也被直接复用。

### 计划偏差

无。

### 下一阶段门禁

完成目录和依赖边界切换，并保持后端、前端、Ruff 与前端构建通过。

## 阶段 1：目录和依赖边界切换

### 目标

先建立清晰的 API、Context、Runs、Workspace、通用工具运行时和持久化边界，不在同一提交中改变上下文保存语义。

### 实际修改

- 将 Chat 平铺模块移动到 `api/`、`context/`、`runs/`、`workspace/` 子包，将通用 Tool 模块移动到 `runtime/tools/`。
- 新增 Chat 聚合 Router，`main.py` 只挂载一个 Chat Router。
- 新增 `api/presenters.py`，集中 Run/Event/Tool/Approval 的读取转换和活动项目运行查询，删除 API Router 之间的相互导入。
- ToolLoop 不再读取 Chat Settings，也不再在模型调用后执行 68% Receipt 压缩。
- 将数据库引擎与 Session 留在 `persistence/database.py`，将迁移执行移入 `persistence/migrations/runner.py`，将默认数据初始化移入 `persistence/bootstrap.py`。
- 更新应用、测试、Monkeypatch 字符串和迁移测试的模块路径，不提供旧路径 re-export。

### 理由

原实现把 HTTP 展示、运行生命周期、上下文策略和通用工具循环交叉在同一层，导致任何压缩调整都会触碰路由和执行器。先切清依赖方向，后续 L1/L2/L3 才能由 Chat Context 层持久化控制，而不会重新污染 ToolLoop。

### 结果

- `main.py -> chat.api.router -> 4 个子 Router`，不存在 Router 到 Router 的导入。
- `database.py` 只保留 Base、Engine、Session 和初始化入口。
- 通用 ToolLoop 不包含全局 Settings 或 Chat 压缩水位。
- 后端全量：`320 passed`。
- 前端全量：`22 files / 76 tests passed`。
- Ruff：`All checks passed`。
- TypeScript 与 Vite production build：通过；仅保留既有的大 chunk 提示。

### 发现并修复的问题

- 修复迁移测试将迁移入口与数据库连接模块绑定的问题，测试现在直接针对 migration runner。
- 修复机械提取 Presenter 时 `_json` 名称替换误伤 `model_validate_json`、`scope_json`、`result_json` 的问题，并增加全量回归确认。
- 修复动态测试导入仍引用旧 Chat 根模块的问题，不增加旧模块兼容层。

### 计划偏差

Runs 中 `creation/recovery/cleanup/locking/finalizer` 等模块暂时保留在职责子包内；它们将在对应生命周期、Memory 和 Revert 阶段合并，避免在尚未实现新语义前先合并、随后再次拆改同一函数。

### 下一阶段门禁

新增严格 Tail/Handoff 模型、单向迁移和 Checkpoint Digest；迁移前后 ToolExecution/ContextArtifact 审计保持一致。

## 阶段 2：新上下文数据模型与单向迁移

### 目标

建立新运行时唯一认可的 Tail、Handoff 和 Checkpoint 边界格式，并将已有终态数据一次性物化，移除 `tool_current_tokens` 数据库设计。

### 实际修改

- 新增严格的 `ContextTail`、`TailGroup`、`RunHandoff` 模型：禁止额外字段，校验版本、递增序号、工具调用/结果配对、工具名称和 Artifact Execution 唯一性。
- `ConversationRun` 新增 `context_tail_json/tokens`、`context_handoff_json/tokens`、`context_handoff_group_seq`，删除 ORM 的 `tool_current_tokens`。
- `RunCheckpoint` 新增 `context_digest`；新检查点基于 Generation、消息边界、规范化 Tail/Handoff 计算 SHA-256。
- 新增 `context_runtime_v1` 单向迁移：终态旧运行从 Message、ToolExecution、WorkspacePatch 物化确定性 Handoff；活动旧运行明确取消；最后删除旧列。
- 迁移保留全部 ToolExecution 和 ContextArtifact，不伪造无法恢复的原始 Tail。
- 更新运行指标持久化、预算读取和 Fork 字段复制到新列。

### 理由

旧字段只保存一个 Token 数，无法证明模型看到过什么，也无法在重启、Fork 或 Revert 后恢复完整边界。版本化 JSON 加严格校验可以让压缩与恢复以同一份持久化字节为准；旧数据只做一次转换，运行期不承担双格式复杂度。

### 结果

- 新格式的非法版本、残缺工具对、乱序组和重复 Artifact 会在进入运行时前失败。
- 旧终态运行获得可验证 Handoff；旧活动运行不会从不可证明的检查点继续。
- 迁移专项验证 ToolExecution/ContextArtifact 行保持、活动运行取消和旧列删除。
- 后端全量：`324 passed`。
- Ruff：`All checks passed`。

### 发现并修复的问题

- 旧 Checkpoint 只保存 Generation ID 和消息序号，无法发现 Tail/Handoff 被错误改写；新增内容摘要并在创建时固化。
- 原 Fork 仅复制 `tool_current_tokens`，没有可复制的实际工具上下文；现已切换为 Tail/Handoff 字段，为阶段 7 的引用重映射建立基础。

### 计划偏差

无。

### 下一阶段门禁

完成文件/目录 Search Code、可靠 Artifact 写入和模型侧分页读取；大结果不得静默丢失。

## 阶段 3：Search Code 与 L0 Artifact

### 目标

统一代码搜索的文件/目录语义，并确保超过模型可见预算的工具结果先完整持久化，再以有界预览进入模型；模型可以按权限分页取回原文。

### 实际修改

- `search_code.path` 现在接受文件或目录：文件只搜索自身，目录递归应用 glob；不存在路径和非文件/目录类型返回明确输入错误。
- Search context key 纳入规范化路径、query、regex、glob、max_results 和实际读取文件集合的内容摘要，避免参数变化或文件更新后复用过期结果。
- L0 写入改为临时文件、flush/fsync、原子替换和长度校验；写入异常直接使工具调用失败。
- 大于 2,500 tokens 的完整 JSON 结果只在 Artifact 保存，`ToolExecution` 保存摘要、校验信息和 Artifact 关联，避免数据库重复存储整份大结果。
- 新增模型工具 `read_tool_output(execution_id, offset, max_chars)`，按字符分页返回内容、总长度、下一偏移、结束标志和 SHA-256。
- 读取权限严格绑定当前 Run 所属 Conversation 与 Branch；缺失记录、越权、校验失败和非 UTF-8 内容均明确失败。
- 工具输出 HTTP 读取接口改为依据 `ContextArtifact` 元数据授权和返回 media type，不再假设所有 Artifact 都是 Shell 日志。

### 理由

Search 的缓存身份必须描述真实依赖，而不是仅描述显示路径；否则同一路径下参数或内容变化会返回错误结果。L0 的核心约束是“完整数据先可靠落盘”，因此预览截断不能发生在 Artifact 成功之前，也不能把辅助 Shell 日志误当成完整 JSON 结果。

### 结果

- 文件搜索、目录搜索、内容变更后的缓存失效、分页读取、跨会话拒绝、损坏拒绝和写入失败传播均有自动化覆盖。
- `read_tool_output` 是一次真实模型工具调用，进入正常 ToolExecution 计数；Artifact、预览和分页不会制造虚拟调用。
- 后端全量：`328 passed`。
- 阶段定向测试：`38 passed`。
- Ruff：`All checks passed`。

### 发现并修复的问题

- 修复 Search schema 声称支持文件、路径绑定却强制目录的契约冲突。
- 修复工作区外授权目录中的搜索结果错误地按项目根计算相对路径的问题。
- 修复 Search cache key 缺少 regex、glob、max_results 和内容依赖的问题。
- 修复 Artifact 原写入流程在进程/磁盘错误时可能留下不可验证文件的问题。
- 修复工具输出下载接口仅允许 Shell Execution、无法读取其他大型工具结果的问题。
- 修复 Shell 的辅助 `.log` Artifact 被错误当作完整 JSON Tool Result、导致审计 data 丢失的问题。

### 计划偏差

无。

### 下一阶段门禁

实现以完整工具组为边界的 L1 Micro-compaction；Tail 每批持久化，达到触发条件后压至目标且不得静默越过 48K 硬上限。
