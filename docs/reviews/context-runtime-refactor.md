# 上下文系统与工具运行时重构实施记录

> 历史记录：本文描述的 L1/L2 与 82%→30% 方案已被取代，不代表当前运行时。
> 现行 L3-only 架构、90%→35% 水位和逐步验证见
> [`../context-management-refactor-worklog.md`](../context-management-refactor-worklog.md)。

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

## 阶段 4：L1 运行内 Micro-compaction

### 目标

让工具上下文在运行内有确定边界：完整工具组先持久化，再按可审计规则转成稳定 Receipt；任何无法满足硬上限的情况明确失败，不删除历史或拆散工具调用。

### 实际修改

- ToolContext 的 Token 统计改为完整序列化 Assistant tool calls 与 Tool Results，不再只统计 `result.content`。
- 删除通用 ToolLoop 的历史轮次回收、重复结果删除和 68% Receipt 入口；通用循环不再自行决定 Chat 上下文淘汰。
- 每个工具批次结束后，Chat 状态回调先将严格 `ContextTail` 原始字节提交数据库，然后计算 L1；压缩成功后将同一 Receipt 字节反写 Loop State 和数据库。
- 新增 L1 固定参数：32K/12 个可压缩调用触发、20K 目标、最近 5 个完整组保护、12K 最小收益、48K 配置硬上限；模型实际可用空间更小时采用更小的有效硬上限。
- 候选按“已被同 Context Key 的新结果覆盖”优先，再按时间从旧到新压缩。
- 保护最近 5 组、未解决错误、尚无后续成功 Execution 的文件修改；审批中的 Assistant/Preflight 保持在 Checkpoint 中，不进入可压缩组。
- Receipt 保留 Assistant 工具输入、结果摘要和 Artifact 身份；有 Artifact 时写入真实 Execution ID，使模型可以直接调用 `read_tool_output`。
- 压缩收益小于 12K 且尚未超过硬上限时保持原 Tail 完全不变；受保护组导致超过硬上限时抛出 `tool_context_exhausted`，原始 Tail 已在失败前持久化。
- 审批 Checkpoint 升级到版本 3，只接受带新 Tail 组状态的当前格式。
- L1 事件记录压缩前后 Token、压缩组数和保护组数。

### 理由

压缩必须由拥有持久化语义的 Chat Context 层执行，否则通用 ToolLoop 既不知道 Fork/Revert 边界，也无法保证重启后使用同一 Receipt。先提交 Raw、再提交 Receipt，使磁盘或算法失败最多留下可恢复的完整输入，而不会留下无法证明的半压缩状态。

### 结果

- 工具调用与结果始终按完整组保存和恢复；Tail 的组 Token 会与其序列化内容进行严格校验。
- 32K 与 12-call 两种触发路径、20K 目标、最近 5 组、未验证修改、未解决错误、更新结果优先、12K 最小收益和 48K 失败均有自动化覆盖。
- 审批恢复使用版本 3 Checkpoint，恢复后先校验并重新持久化 Tail，再继续模型调用。
- 后端全量：`338 passed`。
- 最终 L1/ToolContext 定向：`22 passed`。
- Ruff：`All checks passed`。

### 发现并修复的问题

- 修复旧 `ToolContextBuffer` 在达到预算时无审计地删除早期对话或完整工具组的问题。
- 修复 Tool Token 漏算 Assistant 参数，导致大型 edit 参数不受硬上限约束的问题。
- 修复单次结果预算未扣除 Assistant 参数，可能让批次在写入后意外越过工具硬上限的问题。
- 修复 Tail `token_count` 只校验非负、不验证与实际序列化内容一致的问题。
- 修复旧 Receipt 只暴露 Artifact 文件名、模型却必须用 Execution ID 调用分页读取工具的问题。

### 计划偏差

“当前依赖的文件/符号”由最近 5 个完整组保护；在没有可靠依赖图的情况下不把所有历史唯一 Context Key 永久标记为受保护，避免长任务必然撞上 48K。已消费且被新结果覆盖的相同 Context Key 仍优先压缩。

### 下一阶段门禁

实现同步、隔离、严格 schema 的 L2 Session Memory；Handoff 提交成功后才移除其覆盖的旧组，并验证连续多轮运行结束后上下文不会退化为薄历史。

## 阶段 5：L2 Session Memory 与跨运行延续

### 目标

把运行内已经消费的工具事实沉淀为可验证的结构化 Handoff，使下一轮获得真实目标、决策、文件、验证和错误修正；Memory 调用不得污染主 Agent 对话，也不得改变工具调用计数。

### 实际修改

- 使用当前 Run 的同一 Chat Model Client 发起独立 `commit_session_memory` 强制工具调用；输入严格只有上一版 Handoff、尚未覆盖的 Tail 组、当前用户目标和最终回答。
- Memory 返回必须通过 `RunHandoff` schema，并严格匹配预期 `source_group_seq`；Artifact Execution ID 只能来自上一版 Handoff 或本次输入组。
- Memory Usage 写入 Loop State，记录 `purpose=session_memory`、Prefix Hash 和真实 Token；增加 Model Call，不增加 ToolExecution 或工具调用计数。
- 新增 12K 且 8-call 增量触发；L1 将执行前强制同步；审批边界复查增量条件；任何正常结束的工具型运行强制同步最终回答。
- Handoff 通过 `context_handoff_group_seq + context_handoff_json` CAS 提交。CAS 冲突、Schema 错误、错误边界或越权 Artifact 均直接失败，不重试。
- 正常结束且 Handoff 成功后，才清除其覆盖的旧 Tail，并保留最近 5 个完整组；增量同步与 L1 前同步暂不清组，使 L1 仍可在运行内发挥确定性压缩作用。
- 取消或已失败 Run 不发起 Memory；Memory 失败时原始 Tail 和上一版 Handoff 保持不变，外层运行按错误失败。
- 新 Run 从当前分支 Head Run 继承 Handoff 与全局组序号边界；后续工具组从该序号继续递增，避免跨运行 `source_group_seq` 冲突。
- 历史重建删除旧 Workspace/ToolExecution Receipt 扫描器，直接使用持久化 User、完整/Receipt Tail、最新结构化 Handoff 和最终回答。
- 历史预算改为按完整运行轮次打包，ToolLoop 支持轮次中的 Assistant tool calls、Tool Results、Handoff System Message 和最终 Assistant 边界，不拆工具组。
- 将运行状态持久化和 L1 回调集中到 `tool_session.py`，把 `service.py` 从 547 行降至 367 行；两者均低于编排文件目标。

### 理由

旧历史每轮重新扫描 ToolExecution 和当前工作区生成薄 Receipt，既无法复现模型当时看到的内容，也会在文件变化后改写历史。同步 Memory 以持久 Tail 为唯一输入，CAS 保证不会覆盖并发状态；运行结束只在 Handoff 已成功覆盖原始组后清理 Tail，因此失败路径始终保留可恢复证据。

### 结果

- 连续 Run 可以继承 Handoff 和单调工具组序号；历史请求保留真实 Tool Call/Result 配对、最新 Handoff 与最终回答。
- 12K/8-call、强制结束同步、最近 5 组、CAS 冲突、Schema 失败、错误边界、越权 Artifact、取消不调用和跨运行继承均有自动化覆盖。
- Memory Schema 失败的真实 Run 测试确认：运行失败、只调用一次 Memory、Raw Tail 保留、旧 Handoff 不变，Memory Usage 仍按实际模型调用记录。
- 后端全量：`349 passed`。
- L2/历史/ToolContext 定向：`39 passed`。
- Ruff：`All checks passed`。

### 发现并修复的问题

- 修复跨 Run 工具组重新从 1 编号，导致继承 Handoff 后新增组被误判为“已总结”的问题。
- 修复旧 `pack_history` 只识别 User/Assistant 二元轮次、会丢弃历史 Tool Call/Result 和 Handoff 的问题。
- 修复旧历史在每次请求时读取当前工作区并重建 Receipt，造成历史内容随文件变化的问题。
- 修复 Memory 只凭序号 CAS 时，同一序号的并发 Handoff 更新仍可能被覆盖的问题；CAS 现在同时比较规范化 JSON。
- 修复新增 Memory 后 `service.py` 接近 600 行的问题；状态持久化职责已并入 Tool Session 边界。

### 计划偏差

Handoff 只在所选历史中注入最新一版，不为每个旧 Run 重复注入累积 Handoff；旧 Run 仍保留各自 User、Tail 和最终回答。这样避免同一累积 Memory 在 2–6 轮窗口中重复占用 Token。

### 下一阶段门禁

重做 Generation 压力测量和动态 2–6 轮选择，严格执行 82% 触发与压缩后不高于 30%；API/UI 改用 conversation/active 两类实际上下文 Token。

## 阶段 6：L3 Generation Compaction 与 UI 统计

### 目标

让 L3 的触发与提交都依据模型真正收到的请求，并将压缩后的 Generation 严格控制在输入预算 30% 以内；UI 展示当前 Generation 的全部对话上下文和活动运行工具上下文，不再把统计误解为“最近一次运行”。

### 实际修改

- 删除 `context_prune_ratio`，将目标配置明确命名为 `context_compact_target_ratio`；自动和手动入口都只在实际请求达到 82% 后执行 L3，硬水位维持 92%。
- 压力测量、运行创建和预算预览统一使用 Generation 内全部尚未摘要的完整运行轮次，覆盖 System、工具 Schema、Generation State/Rollup、User、Tail、Handoff、Final Answer 和当前输入；不再按旧软预算静默丢弃轮次。
- L3 最近尾部从 2 个完整轮次开始，低于 16K 时向前扩展，最多 6 轮；Assistant Tool Calls 与 Tool Results 始终成组。
- 最近两轮的工具内部过程超过 16K 时生成确定性 Receipt 投影；投影字节固化在新 Generation 的版本化 `history_projection_json` 中，恢复时不重新生成，也不改写旧 Run Tail、旧 Generation 或 ToolExecution 审计。
- 压缩模型输入加入待压缩轮次的持久 Tail 和最新累计 Handoff，保留目标、决策、文件、验证和错误修正；不重复注入每个旧 Run 的累计 Handoff。
- 新 Generation、Segment 和 Facts 先在未公开事务中构建，再以新 Generation 指针重算完整实际请求；超过 30% 时整笔回滚，Conversation 指针和 revision 不变化。
- 活跃文件在 State 与 Rollup 的并集最多 5 个，总序列化预算不超过 4K；超限模型输出明确失败。
- Context Budget API 删除 `history_tokens/tool_current_tokens`，新增 `conversation_context_tokens/active_tool_context_tokens`；活动 Run 的当前 User 计入对话区，Tail 计入活动工具区，完成后完整轮次进入对话区。
- UI 标签改为“当前上下文对话”，使用服务端 `used_tokens`；运行工具数量使用真实 `ToolExecution` 行数，Memory、Receipt、Handoff 和压缩不会增加工具计数。
- 将 Generation 提交事务拆到 `compaction_commit.py`，`compaction.py` 降至 385 行，提交模块 255 行。

### 理由

若普通请求直接应用 2–6 轮裁剪，第 7 轮会在没有任何压缩事件时静默消失。正确边界是：当前 Generation 的未摘要轮次持续完整累积，达到 82% 后由 L3 把旧前缀变成 Summary，并只为新 Generation 固化 2–6 轮尾部。Generation 级 Receipt 投影同时解决了超大最近工具过程和历史不可变性冲突；修改 Run Tail 会使既有 Checkpoint Digest 失真，因此不能采用。

### 结果

- 82% 边界会进入 L3；82% 以下不调用压缩模型；新请求重算为 31% 时确认事务回滚，只有不高于 30% 才可提交。
- 2→6 轮扩展、16K 超大最近轮次、工具对边界、版本化投影、最多 5 个活跃文件和 4K 文件预算均有自动化覆盖。
- API 测试确认运行中 `active_tool_context_tokens > 0`；运行完成后该值归零，相同 Tail 进入 `conversation_context_tokens`，不会无故消失。
- 后端全量：`353 passed`；Ruff：`All checks passed`。
- 前端全量：`76 passed`；ESLint、Knip、TypeScript 与 Vite production build 全部通过。
- Vite 仍报告 Mermaid 相关大 Chunk 警告；构建成功，该警告属于当前前端基线，阶段 8 再结合真实 E2E 评估是否需要拆包。

### 发现并修复的问题

- 修复压力测量读取全部历史、实际请求却读取受软预算裁剪历史的双实现问题。
- 修复 UI `used` 通过剩余额度反推、会混入工具最小预留并产生偏差的问题。
- 修复活动运行的当前 User Message 未计入任何 Token 分类的问题。
- 修复旧 L3 只检查压缩后低于 82%、没有验证 30% 目标的问题。
- 修复旧 L3 摘要输入只含 User/Final Answer、遗漏真实 Tail 与 Handoff 的问题。
- 修复最近轮次 Receipt 若在请求时临时生成会破坏“恢复使用同一字节”的问题，改为 Generation 级持久投影。

### 计划偏差

新增 `ContextGeneration.history_projection_json`。原计划要求最近两轮过大时使用 L1 Receipt/Handoff，但仅复用 Run Tail 会在 16K–32K 区间无法达到目标，直接改写 Run Tail又会破坏旧 Generation 和 Checkpoint 的可复现性；因此以小型、严格版本化的 Generation 投影固化 L3 实际字节。该字段已加入单向 schema 增量与迁移测试，不提供旧格式双读。

### 下一阶段门禁

Fork、Context Revert 和 Workspace Revert 必须复制或重建 Generation 投影，重映射其中的 Run/Message/Execution/Artifact 引用，并在所有三种 Revert 模式下验证 Context Digest、CAS 和 Artifact 可见性。

## 阶段 7：Fork、Context Revert 与 Workspace Revert 适配

### 目标

让检查点成为可验证、不可变的上下文边界，使 Fork 和三种 Revert 模式严格使用该边界；Fork 必须拥有自己的工具审计与 Artifact，源会话删除后仍能继续读取完整输出。

### 实际修改

- 终态运行先完成 Tail/Handoff 提交，再创建独立的 `reason=checkpoint` Generation 快照；快照按 Assistant 消息序号过滤 Raw Tail 和 Generation History Projection，后续运行不再修改检查点引用的 Generation。
- `context_digest` 纳入 Generation State、Rollup、Fact/Segment/Anchor/Raw ID 集合、History Projection、Run Tail 和 Handoff；Fork/Revert 执行前均重新计算并校验，摘要不一致立即失败。
- Fork 只复制检查点消息边界内的 Message、Run、ToolExecution、RunEvent、WorkspacePatch、Segment、Fact、Tail、Handoff 和 Projection；所有 Message/Run/Execution/Artifact 引用使用新 ID，缺失映射直接失败。
- Fork 为每个 ContextArtifact 创建新元数据和独立存储路径，使用临时文件、fsync 和原子替换复制内容；源 Artifact 校验失败、复制失败或数据库提交失败都会删除本次 Fork 已生成的文件。
- Fork 重新计算每个 Tail Group 的序列化 Token、Run Tail/Handoff Token、Generation 上下文 Token、Stable Prefix Hash 和新检查点 Context Digest，不复制源分支旧 Hash。
- Context Revert 将检查点后的 Message 和 Run 迁移到非活动分支，新 Generation 只继承检查点快照的 State/Rollup/Projection，并使用 revision、branch、previous-generation 三条件 CAS 切换当前指针。
- Code-only Revert 创建不可变纠正 Generation，记录“源码已回退、验证失效”；Context-only Revert 在回退 Generation 中记录“上下文与工作区可能不一致”。Both Revert 仍由同一工作区锁内的文件事务和数据库事务共同完成。
- Code-only 与 Context-only 的受影响路径写入结构化 `workspace_reread_required/workspace_reread_paths`。下一轮强制把首批工具限制为 `read_file`；全部路径的成功读取由 ToolExecution 结果或经 SHA-256 校验的 Artifact 证明，未完成时运行明确失败，完成后清除门禁并增加 context revision。
- `read_tool_output` 继续按 Conversation + Branch 授权；Fork 使用复制后的 Execution/Artifact，不能访问源分支或不可见分支的数据。
- Checkpoint Digest v2 迁移改为包含 Generation 投影；不增加旧摘要双读路径。

### 理由

旧检查点只引用仍会被后续轮次追加的活动 Generation，即使 Tail/Handoff 摘要未变，Fork 也可能读到检查点之后的 Projection 或 State。独立快照把时间边界固化；Fork 对审计对象和文件同时换 ID/存储所有权，才能在删除源会话后仍保持可用。单轴 Revert 会使上下文与文件系统有一侧发生变化，仅写说明文本无法约束下一轮，因此增加可执行、可清除的结构化重读门禁。

### 结果

- 第一轮和后续运行可以共享活动 Generation，但第一轮检查点快照在后续运行结束后仍通过摘要校验。
- Fork 的 Tail、Handoff、Projection、ToolExecution 和 Artifact 不含源 Execution ID 或存储路径；删除源会话和源 Artifact 后，Fork 的 `read_tool_output` 仍可分页读取。
- Code-only、Context-only、Both 三种模式分别验证工作区内容、可见消息、验证失效标记和一致性结果；Context CAS 冲突不会移动消息或 Run。
- 数据库提交失败会回滚已应用的 Both 工作区恢复；文件恢复失败不会提交上下文；Fork 提交失败不会遗留复制的 Artifact 目录。
- Checkpoint Generation 被修改后，Fork 在复制任何数据前因 Digest 不匹配而拒绝执行。
- 阶段定向：`18 passed`。
- 后端全量：`360 passed`；Ruff：`All checks passed`。
- 受影响生产文件均不超过 600 行；最大的 `forking.py` 为 577 行。

### 发现并修复的问题

- 修复检查点 Generation 仍被下一轮追加 Raw Tail、导致历史检查点实际内容漂移的问题。
- 修复 Fork 只复制 Message/Run、没有复制 WorkspacePatch、ContextArtifact 文件和 Artifact Fact 引用的问题。
- 修复 Fork 保留源 Execution ID、Artifact 路径、Projection Run ID 和旧 Stable Prefix Hash 的问题。
- 修复 Fork 数据库提交失败后磁盘文件已复制但数据库记录不存在的问题。
- 修复 Context Revert 只按 revision CAS、没有约束 Branch 和 previous Generation 的并发污染窗口。
- 修复 Code-only/Context-only 仅返回布尔一致性、下一轮仍可直接复用旧文件事实和验证结论的问题。
- 全量回归曾发现无重读状态的审批恢复测试也被 Generation 校验拦截；完成钩子现先检查结构化门禁，只在门禁开启时执行严格 Generation 校验，不为无关运行增加约束。
- 修复 Fork Tail Token 使用整个 JSON 文本估算、没有按实际 Assistant/Tool 消息序列重算的问题。

### 计划偏差

新增独立 Checkpoint Generation，而不是仅在原 Generation 上保存 Digest。原因是原 Generation 是当前分支的活动容器，会在下一次创建 Run 时追加 Raw Tail；仅增强摘要会让合法后续运行把旧检查点变成“已损坏”。该快照是已有 Generation 模型的一个明确 `reason`，没有引入第二套上下文格式。

结构化重读门禁同时应用于 Code-only 和 Context-only。原计划只明确要求 Context-only 下一轮重读，但 Code-only 同样改变了工作区而保留旧上下文；若不重读，历史文件内容和验证也会与磁盘不一致。

### 下一阶段门禁

删除剩余旧路径和死代码，执行全部后端/前端静态检查、单元测试、构建与 E2E；随后使用隔离数据库、Artifact 目录和项目副本完成真实模型长程业务、L1/L2/L3 与 Fork/Revert 验收，并把逐轮证据写入本文档。

## 阶段 8：清理、全量回归与真实业务验收

### 目标

删除重构后不再承担独立职责的旧业务模块，修复真实长程业务暴露的剩余边界问题，并使用隔离数据库、Artifact 目录、真实模型与真实 C++ 工具链完成最终验收。任何失败尝试保留审计，不通过 Mock、调低阈值或替换模型规避。

### 实际修改

- 将聊天运行创建、锁、恢复、清理并入 `runs/lifecycle.py`，将终态写入并入 `runs/service.py`；删除 `cleanup.py`、`creation.py`、`finalizer.py`、`locking.py`、`recovery.py`，没有兼容导出或旧路径别名。
- 将模型可见工具参数审计与数据库展示审计分别集中到 `runtime/tools/audit.py` 和 `runs/audit.py`，去除 API、事件、Loop 和测试中的重复 JSON 解析。
- 最终回答达到供应商输出上限时，使用执行 Ledger 发起独立 `purpose=final_answer` 调用；只持久化完整短答，不保存被截断正文。
- Doom Loop 改为跨轮累计相同调用指纹；修改型调用清除无关读取计数，但保留自身计数。单轮同批重复的无效调用只进入一次纠错轮，只有后续模型轮再次生成相同无效指纹才停止。
- Fork 对空 `artifact_path` 不做映射；非空引用仍要求严格存在。Fork 验收忽略已复制的源 Head Run，只等待真实新 Run。
- Revert 重读路径只包含文本补丁，不再把构建产物元数据当作源码；Both Revert 使用 Checkpoint Git Tree 精确恢复文本快照，Code-only 保持冲突感知的补丁回退。
- `GitObjectStore` 增加严格 `read_tree`；工作区快照恢复先验证全部路径和 Blob，再进入文件事务。
- L1 的有效触发、目标和硬限改为 `min(固定工具预算, 当前请求剩余输入空间)`；保留固定 32K、12-call、20K、12K 最小收益和最近 5 组规则，解决长会话尚未到 32K 就先撞总输入上限的问题。
- L3 为 Summary System Message 与 JSON 序列化显式预留 512 Token；紧邻 30% 边界时减少保护尾部至最近 2 轮，避免估算低于目标、实际序列化略超目标。
- 真实验收器拆出 API、环境/构建、证据、恢复和 Revert 模块；每个阶段状态即时写入 `result.json`，终态 Run 恢复不重复执行工具或伪造活动 Token 峰值。
- 验收器的 active→conversation 断言按 Generation 边界判断：无 L3 时要求对话 Token 严格增长；同次创建发生 pressure Generation 时要求终态 `used_tokens` 高于该 Generation 的 `after_tokens`。
- Generation、Checkpoint、Run、Message 等 ORM 数据在 Session 内冻结为标量快照，避免异步等待 Checkpoint 后读取已过期对象。
- L3 触发证据直接读取不可变 Generation 的 `before_tokens/actual_ratio`，不再错误使用压缩后成功 Run 的 Preview；恢复集合纳入 `failed_attempts`，同一失败 Run 不重复登记。

### 理由

真实业务不是只验证“能否得到最终回答”，还会反复经过工具预算、模型输出上限、进程恢复、构建产物、Fork Artifact 和三种 Revert。阶段 8 暴露的问题都位于这些边界：固定工具硬限没有考虑长会话的剩余空间、30% 目标没有计算序列化外壳、验收器混淆 L3 前后 Generation。修正均落在唯一负责该语义的层，不增加备用模型、静默裁剪、重试或旧实现兜底。

### 无用业务代码审计

- `python -m vulture backend/app --min-confidence 80`：无输出，未发现高置信度未使用生产符号。
- `npm run lint:dead-code`：Knip 无输出。
- 已删除五个聊天运行旧模块，共移除约 430 行拆散的创建/锁/恢复/终态代码；`rg` 确认没有旧聊天模块导入。
- `context_prune_ratio`、旧 `context_target_ratio`、ORM `tool_current_tokens` 和旧 68% ToolLoop 压缩入口只存在于迁移/回归断言或历史审阅文档中，生产运行路径没有双读。
- 生产 Python 文件均不超过 600 行；最大文件为 `runtime/tools/loop.py` 600 行，`context/forking.py` 578 行，`context/budget.py` 538 行，`runs/service.py` 441 行。

### 自动化门禁结果

- 后端：`PYTHONPATH=backend .venv/Scripts/python.exe -m pytest backend/tests -q` → `374 passed, 1 warning`；警告为第三方 Starlette/httpx 弃用提示。
- Ruff：`.venv/Scripts/python.exe -m ruff check backend/app backend/tests scripts` → `All checks passed`。
- 前端单测：`npm test -- --run` → `22 files, 76 passed`。
- ESLint：`npm run lint` → 通过。
- Knip：`npm run lint:dead-code` → 通过。
- TypeScript/Vite：`npm run build` → 通过；仍有既有 Mermaid 大 Chunk 警告，没有构建错误。
- 浏览器 E2E：`npm run test:e2e` → `6 passed`。
- `git diff --check`：通过，仅有 Git 的 LF→CRLF 工作区提示。

### 真实验收环境与总结果

- 验收目录：`D:\provenact\data\acceptance\context-refactor-20260721T045844Z`。
- 隔离数据库：`D:\provenact\data\acceptance\context-refactor-20260721T045844Z\runtime\data\metadata.db`。
- 最终证据：`D:\provenact\data\acceptance\context-refactor-20260721T045844Z\result.json`，状态 `passed`。
- 真实模型：`opencode_go:deepseek-v4-flash`；主 Profile 为 256K，压缩 Profile 声明窗口 96K、实际输入上限 77,120。
- 主 Conversation：`00b592bf-ab47-4d32-a056-7ef2b39706c7`；Project：`bb7ba1ea-7665-4f9a-93f7-9601f92b2830`。
- Fork Conversation：`09506bde-cc93-49aa-97e6-4fcd63c94f00`。
- 96K Conversation：`2893e3ec-c65f-470d-a637-ff00e9e3c21b`；Project：`0687cef6-51de-44ec-8260-764a9c6ad441`。
- 主业务从原始提示 `用c++写一个深度学习框架，要求能进行mlp cnn trans` 开始，至少 5 次“继续”后形成可构建项目；组件检查确认 MLP、Conv2D/CNN、Transformer、训练/前向示例、CMake 和自动化测试均存在。
- 主业务成功轮共 26 个，记录 464 个真实 ToolExecution、734 次模型调用、6 次缓存命中和 204 个 Artifact 工具结果。
- Fork 延续轮记录 18 个真实 ToolExecution、23 次模型调用和 5 个 Artifact 工具结果。
- 96K 的 12 个成功轮记录 403 个真实 ToolExecution、578 次模型调用、13 次缓存命中和 179 个 Artifact 工具结果；包含失败尝试后，该会话数据库不可变 ToolExecution 总数为 429。
- 每个成功 Run 的 API `tool_execution_count` 与数据库计数一致；Session Memory、Receipt、Handoff 和 L3 没有生成虚拟工具调用。

### 主业务逐轮 Token 分类

表中“前对话/后对话”为 `conversation_context_tokens`，“活动峰值”为该轮观测到的 `active_tool_context_tokens` 最大值。

| 轮 | Run ID | Generation/原因 | 前对话 | 活动峰值 | 后对话 | 工具 | 模型 |
|---:|---|---|---:|---:|---:|---:|---:|
| 1 | `930a1acf-2d3c-41c2-aaf9-483f3b19abdb` | 1/initial | 1 | 35363 | 3168 | 65 | 103 |
| 2 | `a1243c76-6540-498d-bb23-939743662c0b` | 1/initial | 3168 | 32634 | 14363 | 66 | 104 |
| 3 | `9b4240b4-b435-435b-b931-a0d9c513cea5` | 1/initial | 14363 | 32466 | 20067 | 65 | 108 |
| 4 | `a785ade3-d346-4d7b-af78-d2d6fb5e4427` | 1/initial | 20067 | 32151 | 24324 | 65 | 111 |
| 5 | `5e55ebb1-bf75-4012-b33a-9a7adadf8fd2` | 1/initial | 37184 | 32033 | 41029 | 65 | 110 |
| 6 | `831ad646-8009-4f09-9452-fe3627af7a68` | 1/initial | 75527 | 20284 | 82927 | 17 | 21 |
| 7 | `39e6b1bf-e554-44f1-9763-88ebe64ecdef` | 1/initial | 82927 | 11624 | 95247 | 5 | 7 |
| 8 | `2220b9ca-92a3-42d0-88ce-b1e1d9dee85e` | 1/initial | 95247 | 1278 | 96696 | 3 | 5 |
| 9 | `1529522d-667c-42df-8973-b3f3686f2a57` | 15/rollback | 95247 | 1246 | 96787 | 3 | 5 |
| 10 | `a0c52d13-ca07-409b-bc29-6f72a2ee87af` | 17/workspace_correction | 96787 | 2854 | 100004 | 2 | 4 |
| 11 | `44ca1cd8-6cf4-4fb9-950e-c824c3f86656` | 17/workspace_correction | 100004 | 1252 | 101496 | 3 | 5 |
| 12 | `9e68b54b-5fd5-4577-a8d9-82c35640262c` | 20/rollback | 95247 | 13389 | 102369 | 9 | 12 |
| 13 | `59a8dec3-ffd7-49a8-8a20-d200963ffc8c` | 24/rollback | 95247 | 1332 | 96748 | 3 | 5 |
| 14 | `a779f5f5-e1f4-4eff-ab68-70b25a29b6ba` | 26/workspace_correction | 96748 | 2830 | 99544 | 2 | 4 |
| 15 | `7753ddf4-fab2-4bdf-9c7d-8b24ca5eeac3` | 26/workspace_correction | 99544 | 1276 | 100943 | 3 | 5 |
| 16 | `c0404eb2-dd3c-47ee-9241-56f2632edf3a` | 29/rollback | 95247 | 16871 | 100640 | 12 | 15 |
| 17 | `79f8e62f-6692-4a14-a44b-5cc69d952fda` | 31/workspace_correction | 100640 | 3706 | 104651 | 5 | 7 |
| 18 | `518cd4df-0888-48b3-9551-289b9a49f53e` | 33/rollback | 122167 | 1474 | 123970 | 4 | 6 |
| 19 | `d81e1ff6-e736-4279-92b4-42ebf3d6feeb` | 36/workspace_correction | 123970 | 3098 | 127346 | 3 | 5 |
| 20 | `a55acb7e-48e8-4ff1-9016-a57c18a14a63` | 36/workspace_correction | 127346 | 1437 | 129101 | 4 | 6 |
| 21 | `96530556-265b-4b41-900d-15bab3bcea16` | 41/rollback | 95247 | 1451 | 97069 | 4 | 6 |
| 22 | `0e06353b-d6c4-4779-8242-e7c46ff71edf` | 43/workspace_correction | 97069 | 3083 | 100455 | 3 | 5 |
| 23 | `0a9b5274-4e79-40f9-aec5-d5f8b525d4ea` | 43/workspace_correction | 100455 | 1790 | 102371 | 5 | 7 |
| 24 | `886bf40c-5f83-4743-a721-c378a4532635` | 46/rollback | 95247 | 7213 | 99176 | 7 | 9 |
| 25 | `4e35220f-f852-4d5a-8c14-1a2ccd3a1ea7` | 48/workspace_correction | 99176 | 5772 | 101565 | 8 | 10 |
| 26 | `c43c4287-2364-4020-9362-b55d4070b431` | 51/rollback | 95247 | 31944 | 99909 | 33 | 49 |

主流程的对话区随成功轮累积；表中的回落均对应显式 Rollback/Workspace Correction Generation。活动工具 Token 在运行结束后归零，其持久 Tail/Handoff 进入对话投影。

### 96K 压缩业务逐轮 Token 分类

| 轮 | Run ID | Generation/原因 | 前对话 | 活动峰值 | 后对话 | 工具 | 模型 |
|---:|---|---|---:|---:|---:|---:|---:|
| 1 | `7bbe9062-4b0e-45c0-98a9-7ec91cbd9d06` | 1/initial | 11248 | 35241 | 18769 | 67 | 95 |
| 2 | `2ed1be48-3195-4427-bb9d-8c204a1f0626` | 1/initial | 18769 | 32028 | 24631 | 69 | 103 |
| 3 | `6e60e6a7-0b6f-4a6b-afa5-9179f3eca157` | 1/initial | 24631 | 38534 | 28584 | 65 | 106 |
| 4 | `6d6d1e30-9882-4b4d-9d2f-f79cb702ba9f` | 1/initial | 28584 | 34283 | 37638 | 65 | 99 |
| 5 | `db0f76b4-3f6c-4332-89d0-ccd7b9f39379` | 1/initial | 37638 | 13188 | 47358 | 7 | 10 |
| 6 | `75816376-e797-49ee-bb54-451a32ad4c8e` | 9/pressure | 17060 | 0 | 17060 | 44 | 49 |
| 7 | `3f596dd7-8cfe-4d58-a32a-6a5e44aaac72` | 9/pressure | 17060 | 20944 | 23391 | 15 | 19 |
| 8 | `12a1ee17-b806-42d0-88ce-b1e1d9dee85e` | 9/pressure | 23391 | 16505 | 26704 | 15 | 19 |
| 9 | `85657480-f752-49b0-8ea3-8060d827a0f2` | 9/pressure | 26704 | 40151 | 31697 | 50 | 66 |
| 10 | `b5f61d2d-9912-4e6d-8636-caacb1e7f04e` | 9/pressure | 35430 | 0 | 35430 | 1 | 3 |
| 11 | `5df7bcf0-90a1-43d9-976d-806c3be4dc57` | 9/pressure | 35430 | 923 | 37124 | 1 | 3 |
| 12 | `09c42db9-48f9-40b3-b0e4-01bbe76cbf1f` | 9/pressure | 37124 | 3887 | 41732 | 4 | 6 |

第 6、10 轮由恢复器登记终态，无法伪造运行期峰值，因此峰值记录为 0；数据库中的 Tail、Handoff、ToolExecution、ModelCallUsage 和 Checkpoint 均经过校验。

### L1/L2/L3 证据

- L1：96K 会话记录 18 个 `context_compaction` 事件；真实运行多次观察到 Tail 在 32K 附近降至约 20K，受保护组不足以释放 12K 时保持前缀不变。
- L2：96K 会话记录 185 个 `purpose=session_memory` 模型调用；模型调用计数增加，ToolExecution 数量不变。
- L3：Generation `e99f62a4-5cd9-4390-a7e9-29a444f30dbf`，`reason=pressure`，`before_tokens=77328`，输入上限 77,120，触发比例 100.27%；`after_tokens=12600`，实际比例 16%，低于 30%。
- L3 后继续完成 7 个成功业务轮次并再次实际构建/测试，证明摘要不是只满足统计而无法续写。
- 曾出现 Run `31d2461d-be1e-4456-a0fb-0f9daee8768e` 在固定 32K 之前撞总输入硬限；修正动态 L1 后，替代 Run `75816376-e797-49ee-bb54-451a32ad4c8e` 在同一会话完成 44 个真实 ToolExecution 并成功结束。

### Search、Artifact、缓存与分页读取

- 工具链验收 Run：`39e6b1bf-e554-44f1-9763-88ebe64ecdef`。
- `search_code` 分别对单文件 `acceptance_tool_probe.txt` 和目录 `.` 执行，共 2 次真实调用。
- `read_tool_output` 使用同一 Execution ID 和 `next_offset` 完成两页读取，共 2 次真实调用。
- 关联 Artifact Execution ID：`f036505c-29c2-509b-90a2-962ea88cad2d`、`5fb29355-a071-5598-8058-9e5f08c1cde8`、`53b70cf2-c9fd-5f04-90e1-1f91c50c7152`。
- 三个会话成功轮共观察到 19 次缓存命中；每个命中仍对应一次真实 ToolExecution，没有因缓存或压缩改变工具计数。

### 构建、Fork 与 Revert 结果

- 主项目首次独立构建日志：`build-primary-turn-6.json`；CMake configure、Ninja build、CTest 全部返回 0，`test_all` 通过。
- 96K 最终构建日志：`build-compact-96k-turn-12.json`；`test_tensor/test_ops/test_mlp/test_cnn/test_transformer` 共 5 项全部通过。
- Revert 后最终构建日志：`build-after-reverts.json`；重新编译静态库、Demo、测试，CTest `1/1` 通过。
- Fork 基线 Checkpoint：`c40671cf-352b-416c-b83f-4194f694b687`；Fork 延续 Run：`ee9e54d4-6c0c-46cf-bf00-55ce3abaf1ad`；Fork 终态 Checkpoint：`c60c6f00-0c33-429c-a66d-6b0ccbadcc36`。
- Fork 延续轮从 94,833 对话 Token 增至 99,587，活动工具峰值 22,855；源 Artifact 与 Fork Artifact 独立，分页读取和后续构建正常。
- Code Revert：Generation 43，`workspace_reverted=true`、验证失效并强制重读。
- Context Revert：Generation 46，工作区保留、上下文标记不一致并强制重读。
- Both Revert：Generation 51，`workspace_reverted=true`、`context_workspace_consistent=true`；后续 Run `c43c4287-2364-4020-9362-b55d4070b431` 完成 33 个工具调用并通过构建测试。

### 失败与中断审计

- `e19ae203-99c4-48e5-8d2e-757b7fa3111b`：最终回答达到模型输出上限；修复为 Ledger 投影短答，未保存截断内容。
- `69f1c73b-dbcc-41d6-b0fb-a00bf0f46723`：同批重复无效工具调用被误判为跨轮 Doom Loop；修复后同批只触发纠错，跨轮重复才停止。
- `31d2461d-be1e-4456-a0fb-0f9daee8768e`：长会话中固定 L1 阈值晚于总输入硬限；修复为动态剩余空间硬限。
- `927868c9-59f0-462d-9e6e-a141de8964da`：Revert 重读错误包含 Build 元数据；修复为只使用文本补丁路径。
- `398bf686-38c9-4452-99e1-e43974eff9f2`、`76451b9f-91fd-4bce-9091-f05e5d6e938b`：修改型工具运行期间外部进程中断；为避免重复副作用不自动重试，证据保留为外部中断。
- Fork 空 Artifact 路径、Both Revert 漏恢复非活动分支修改、A/B/C 缓存读循环、L3 序列化边界、验收 Generation/ORM 生命周期问题均有对应回归或真实验收证据。

### 结果

- 上下文在正常业务中随轮次积累；只有记录明确的 L1、L2、L3 或用户发起的 Revert Generation 会下降。
- 活动工具区在运行内有界增长，运行结束后归零；Tail/Handoff 和完整审计转入当前 Generation 的对话投影，不再“运行中无限膨胀、结束后只剩一点”。
- UI/API 的对话统计覆盖当前 Generation 的所有实际选中轮次，不再只统计最近一次运行。
- ToolExecution、ContextArtifact、Generation 和 Checkpoint 保持不可变审计；压缩与 Memory 不虚增工具调用。
- 主业务、96K 长程业务、Search/Artifact、Fork、三种 Revert 和最终构建均通过，阶段 8 验收状态为 `passed`。

### 计划偏差

- 真实 96K 压缩在恢复失败 Run 后达到 100.27%，而不是刚好在 82% 附近；没有修改阈值，L3 仍由真实 `≥82%` 请求触发并压至 16%。
- 主业务为了完整验证外部中断恢复、Fork 和三种 Revert，最终保留 26 个成功轮，超过最低 6 轮；所有额外轮次均属于原验收范围。
- 真实验收中发现产品缺陷后允许修改代码并从同一隔离数据库恢复；失败 Run 和中断未删除，最终结果只把成功 Run 计入业务轮次。

### 下一阶段进入条件

无后续阶段。阶段 8 独立提交后，本计划完成；验收目录与 `result.json` 保留供复核，原项目和用户已有前端工作区修改不纳入本次提交。
