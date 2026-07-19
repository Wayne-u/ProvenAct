# 上下文分代、检查点与回滚实施记录

日期：2026-07-18

分支：`codex/light-context-management`

## 目标与约束

- 用缓存优先的分代上下文替换 Memory V2，并提供代码、上下文和组合回滚。
- 每个大阶段必须完成审查、测试、冗余清理和文档更新后独立提交。
- 不保留旧新双实现，不增加多层 fallback；生产文件原则上不超过 600 行。
- 实施中发现的相关旧问题可以修复，但必须有复现、回归测试和范围说明。

## 前置阶段：删除 Deep Research

原因：产品不再需要独立的 Planner、Researcher、Reviewer、Writer 调度链；普通 Chat 已具备知识检索、代码工具、Shell、审批、运行审计和工作区回退能力。保留两条 Agent 执行链会增加上下文与检查点改造的重复状态。

实施结果：

- 删除 `backend/app/features/research`、研究步骤模型、调度恢复和研究专用配置。
- API 只接受普通 Chat Run，不再暴露 `deep_research` 模式。
- 删除前端深度研究开关、设置浮层和 `/agent` 命令。
- 一次性迁移清理历史 Deep Research Run、消息、步骤和产物，不保留失效展示。
- 普通 Chat 的知识库检索、代码读取、Shell、审批、审计和回退保持不变。

审查与清理：

- 删除后端研究执行链、研究专用模型字段及前端入口，净删除超过 4,000 行；产品和测试代码中不再存在研究模式分支。
- 将仅用于历史数据清理的迁移隔离到 `deep_research_removal.py`；`database.py` 回落到 569 行，当前 Python、TypeScript、TSX、CSS 生产文件均未超过 600 行。
- 删除残留的研究模式 CSS、命令解析、偏好存储、运行恢复及无效测试，不保留旧 API 兼容层。
- 审查迁移测试时发现产物清理曾错误读取进程启动时缓存的全局配置，导致隔离数据目录下可能删错位置；已改为使用当前数据库绑定的 `artifact_dir`，并用历史 Run 迁移用例覆盖。

测试结果：

- 后端全量：311 passed。
- 前端全量：21 个测试文件、70 passed。
- 后端质量：Ruff、Vulture 通过；迁移与运行分发定向回归 17 passed。
- 前端质量：ESLint、Knip、TypeScript/Vite 生产构建通过。
- 差异检查无空白错误；业务代码仅在一次性迁移中保留 `deep_research` 历史标识。

提交主题：`refactor(research): remove deep research`。

## 阶段一：私有分代数据核心与 Memory V2 切除

原因：Memory V2 把单份可变 JSON、压缩边界和固定最近轮数同时耦合到运行创建、Prompt、API 与 UI。它无法准确表达分支、代际、不可变事实、检查点和三类回滚，也会让缓存前缀随每轮状态重写。继续兼容旧字段会形成双事实源，因此直接切换。

实施结果：

- 新增 `ConversationBranch`、`ContextGeneration`、`ContextSegment`、`ContextFact`、`ContextArtifact`、`RunCheckpoint` 和 `ModelCallUsage` 数据结构；会话只保存当前 branch、generation、head、revision 和下一个消息序号等指针。
- 新会话在同一事务中建立 root branch 与 generation 1；消息获得分支内单调 `seq`，Run 绑定 branch。运行创建使用 `context_revision + next_message_seq + generation` 做 CAS，冲突时整轮消息、Run 和 raw tail 一并回滚。
- 定义完整的 `ContextState` v1 结构，包含目标、成功条件、约束、偏好、决策、关键发现、进度、问题、验证、活跃文件、下一动作和不确定项，并保留消息来源 ID。
- Context Builder 按当前 branch 和消息序号读取全部有效 Run，不再按轮数截断到最近 6 轮；当前阶段仍按真实模型输入预算装箱，下一阶段再加入 68/82/40/92 水位和分段摘要。
- Prompt 只接受当前 generation 的语义状态；预算字段由 `memory_tokens` 改为 `semantic_tokens`。提供只读 `/context-state`，不提供内部状态编辑 API。
- 一次性 SQLite 迁移为现有消息回填 branch 与稳定序号，以全部原始消息建立 generation 1，然后删除 `memory_json`、`memory_until_message_id` 和 `memory_revision`。旧 Memory JSON 不转换、不保留双读；原始消息保持不变。
- 删除 Memory V2 维护器、Schema、配置、自动轮次触发、`/memory` 与旧 `/compact` 实现。前端阶段性只展示真实预算；新的按水位 `/compact` 会在阶段二随压缩事务一起恢复，避免保留无语义的兼容占位实现。
- 运行时状态仍只进入应用元数据数据库；没有在 `Project.root_path` 创建任何记忆、上下文或 Artifact 文件。项目文件侧仍只允许后续使用 `AGENTS.md` 作为用户维护规则。

审查与清理：

- 删除约 445 行 Memory V2 生产实现及约 700 行旧记忆专项测试，以 generation、迁移、无固定轮数和 CAS 竞争测试替代；整个阶段总差异净删除超过 1,500 行，没有堆叠双实现。
- 全量测试暴露多个旧夹具绕过正式 API、直接插入无 branch/seq 消息的问题；只重构测试构造器，未给生产表增加空分支、空序号或自动补写 fallback。
- 审查迁移重置路径后，将所有 context 表纳入旧聊天表切换的正确创建/删除顺序，避免历史 cutover 留下孤立 generation。
- 删除审查发现的无用状态读取函数、旧日志变量和无用导入；`database.py` 为 567 行，其余本阶段新增生产文件均明显低于 600 行。
- 新增独立旧库迁移测试，验证两条原始消息按时间稳定回填、raw tail 完整、旧 Memory 三字段确实删除且迁移 marker 写入。

测试结果：

- 后端全量：304 passed（包含 API、运行恢复、审批竞争、项目迁移、Shell cutover、工作区撤销和新分代迁移）。
- 前端全量：21 个测试文件、70 passed。
- 后端质量：Ruff、Vulture 通过；`compileall` 与差异空白检查通过。
- 前端质量：ESLint、Knip、TypeScript/Vite 生产构建通过。
- Context 关键定向回归：generation 初始化、8 轮对话无固定轮次截断、CAS 冲突原子回滚、旧 Memory 数据库迁移均通过。

提交主题：`refactor(context): introduce private generation state`。

## 阶段二：缓存优先的水位压缩与私有 Artifact

原因：按“对话轮数”切代会在上下文仍很空时制造无意义缓存冷启动；等上下文填满后再一次性强制摘要又会把失败风险推到极限水位。最终采用 token 水位驱动，并把可确定清理与有损语义摘要分开。普通追加不会重写 Current State 或 Rollup，同一代的系统语义前缀保持稳定。

架构决策：

- 自动维护只看预计输入比例，不按累计轮次触发。低于 68% 只追加；Run 内达到 68% 后把已被模型消费的旧工具正文降为 Receipt，并移除被同一 context key 新结果覆盖的重复读取、测试结果和代码视图。
- 新 Run 预计输入达到 82% 才调用模型进行语义压缩。68%–82% 之间不调用摘要模型；原始用户/助手消息不能作为“确定性清理”对象，因此保持原代不变。
- 切代目标水位为约 40%。模型输出上限由 40% 目标、固定前缀和受保护尾部共同计算；默认保护最近 4 个完整轮次，若这 4 轮本身超过输入预算 40% 则保护 2 轮。若压缩结果仍未低于 82%，事务拒绝切代，不重试、不调用备用模型、不写入半成品 generation。
- 手动 `/compact` 使用同一条切代事务，但只有当前占用高于 40% 才执行；没有兼容旧 Memory 压缩器。
- L0 Raw Tail、L1 `ContextSegment`、L2 Rollup、Current State 和去重后的 active Facts 均由不可变 generation 引用。后续切代只处理当前 generation 的 raw tail，避免再次摘要已退出 Context View 的早期轮次。
- 大型工具结果与 Shell 日志迁移到操作系统私有应用目录 `private-state/context-artifacts`；模型和数据库只持有不含本机绝对路径的 storage key。Artifact 写入后记录 SHA-256、字节数、token 数和媒体类型，压缩只替换模型可见正文，不删除 Artifact。
- `stable_prefix_hash` 只覆盖规范化系统消息和稳定排序的工具定义，不把追加的用户消息、Run ID、时间或动态 token 数写入哈希。每次模型调用保存供应商、模型、input/output/cached input token 和 prefix hash，不保存原始 Prompt，也不推测供应商未返回的缓存量。
- 大型单工具模型可见结果上限从 4K 收紧为 2.5K tokens；完整正文仍在 Artifact 中。该取舍减少 Run 内工具结果抢占历史对话的概率。

实施结果：

- 增加统一 `measure_chat_context_pressure` 与唯一 `maintain_context` 入口；创建 Run 前先评估并按需切代，提交 generation 时使用 conversation revision 与 generation ID 双条件 CAS。
- 新 generation 保存父代、压缩边界、累计 Segment 引用、active Fact 引用、受保护 raw tail、压缩前后 token 和实际水位。摘要中的 Current State、Rollup 和 Facts 所有消息来源都必须属于当前会话，否则拒绝提交。
- Context Builder 现在只装入当前 generation 的语义前缀和 raw tail；所有原始消息仍留在消息表供审计、回滚和 Fork 使用。
- Tool Context 在模型消费一批结果后才做 68% 确定性清理，因此当前调用看到的是完整工具结果，下一次调用看到 Receipt；Receipt 可重复清理而不丢失 Artifact ID。
- 恢复新的 `POST /conversations/{id}/compact`，前端恢复 `/compact` 命令并明确反馈“已切代”或“低于手动水位无需压缩”。自动压缩不弹确认框或 Toast。
- `ConversationRun` 绑定执行时 generation，`ModelCallUsage` 按 Run 调用序号幂等落库，为后续双供应商真实缓存门禁提供原始指标。

审查与清理：

- 首轮全量测试发现 `generation_id` 曾误传给 Message 而不是 Run，及压力 DTO 漏声明 `semantic_tokens`；均在阶段提交前修正并由 Run 创建、API 和竞争测试覆盖。
- 人工审查发现切代查询一度读取整条 branch，会重复摘要已经压缩过的旧轮次；改为严格读取当前 generation 的 raw-tail ID。
- 人工审查发现旧 Rollup 可能合法引用已退出 raw tail 的原始消息；来源校验改为会话全部原始消息，同时递归校验 Current State 内的来源，仍拒绝跨会话 ID。
- 人工审查发现重复执行 Receipt 清理会丢失已有 `artifact_id`；序列化改为同时识别完整结果的 `artifact_path` 与 Receipt 的 `artifact_id`，并增加两次连续清理回归测试。
- 将工具 Artifact 与文档解析 Artifact 分离，避免把知识库解析产物误迁出既有数据目录；只把模型上下文相关的 Run Artifact 放入私有目录。
- 68%–82% 的会话级维护不再返回虚假的 `pruned` 状态，因为跨 Run 没有可安全删除的原始消息；真正的确定性清理发生在 Run 内工具消费边界。
- `context_compaction.py` 约 480 行；本阶段实质修改的生产文件均未超过 600 行。Ruff、Vulture 和 Knip 未发现新增死代码。

测试结果：

- 后端新增定向测试覆盖 68%–82% 不调用摘要、82% 切代、最近 4 轮保护、原始消息不删除、无效 JSON 零修改、稳定前缀、工具 Receipt、重复读取替换、缓存指标幂等落库和手动 `/compact` 低水位行为。
- 后端全量门禁：311 passed；唯一 warning 是 FastAPI TestClient 上游的 Starlette/httpx 弃用提示。
- 后端质量：Ruff、Vulture、Bandit、`compileall` 和差异空白检查通过。
- 前端全量：21 个测试文件、70 passed；ESLint、Knip、TypeScript/Vite 生产构建通过。
- 本阶段只验证供应商缓存统计的存储与资格哈希，不用 Mock 指标冒充真实缓存命中；DeepSeek 与 OpenCode Go MiMo 2.5 的非零缓存率和中位缓存占比留到最终真实长业务验收。

提交主题：`feat(context): add cache-aware compaction`。

## 阶段三：终态检查点、三类回滚与 Fork

原因：已有 `WorkspacePatch` 能安全撤销单个 Run 的文本修改，但没有“选定 Run 完成时”的会话头、上下文代和整棵源码树身份，因此无法区分仅代码回滚、仅上下文回滚和原子组合回滚，也无法在不复制聊天展示的前提下 Fork。

架构决策：

- 每个新终态 Run 创建一个 `RunCheckpoint`。工作区正文继续复用私有 Git object store，检查点只保存文本树 ID、全工作区摘要、变更路径、模型/Thinking/Scope、branch、generation、消息边界和 context revision，不把文件正文写进数据库。
- 新建下一轮、执行回滚或 Fork 时若终态检查点尚未落库，会先完成同一检查点创建；工作区捕获由 workspace lock 串行化，避免下一轮修改越过检查点边界。
- 统一 `POST /runs/{id}/rollback` 接受 `code | context | both`。代码模式恢复“所选 Run 完成后”的工作区，即按顺序聚合并撤销所有后续 Run 的文本 patch；后续 Run 标记为代码验证过期。
- 上下文模式保留所选 Run 及其回答，把后续消息和 Run 移到非活动审计分支，以所选检查点的 generation 创建新的 rollback generation。消息和旧 generation 不删除；新消息序号继续单调增加，不复用已存在序号。
- 组合模式先校验全部目标文件仍等于后续 Run 的最终 post-image，再应用文件恢复和数据库分支切换。数据库提交失败时利用已经存在的 staged backup 恢复工作区，结果只能全部成功或全部不变。
- 现有 `/workspace-revert` 保留为“只撤销这个 Run 的代码修改”的卡片动作；它仍要求当前文件等于该 Run 的 post-image，不做猜测性合并。
- Fork 新建同项目会话，复制检查点语义状态、active Facts、Segments 和 raw tail。raw tail 消息标记为 `context-only`，模型可以继续使用，但聊天列表不展示完整历史；Fork 来源保存在 conversation 指针中。当前文本树与检查点不同时，克隆的历史 Run 标记代码验证过期。

实施结果：

- 新增检查点捕获、上下文回滚和 Fork 三个职责模块；统一回滚与 Fork API 复用原有 workspace reversion，不建立第二套文件恢复器。
- 会话消息列表只返回当前活动 branch 且非 context-only 的消息；被回滚后缀和 Fork 隐藏尾部仍保留在数据库中供审计与模型上下文使用。
- `ConversationRun` 增加 `code_validation_stale`，Message 增加 `is_context_only`；SQLite 增量迁移直接添加字段，不增加旧新读路径。
- 组合回滚返回检查点、活动 branch、generation、实际工作区恢复、失效 Run 数量和代码/上下文树一致性。

审查与清理：

- Fork 最初只复制回答正文，审查后补齐失败 Run 的真实 error，避免合成失败历史丢失原因；不复制工具执行明细，因为 Fork Prompt 只需要安全的终态说明。
- Fork 的 Current State、Rollup、Segment 和 Anchor 来源 ID 会映射到 context-only 副本；未进入尾部的旧来源 ID被移除，语义文本仍保留，并由 `forked_from_checkpoint_id` 提供审计链。
- 上下文回滚不复制前缀消息或删除后缀，而是把后缀整体移入审计 branch，避免同一消息多 branch 所有权和 seq 唯一约束冲突。
- 工作区一致性使用只含可恢复文本的 tree ID，不因明确不参与回滚的 build/binary 元数据产生假冲突。
- 新模块分别约 90、130、190 行；扩展后的工作区路由约 310 行，本阶段生产文件均低于 600 行。

测试结果：

- 新增真实文件测试覆盖：两次 Run 修改同一文件、终态检查点、Fork 不展示历史但保留 context-only 消息、组合回滚恢复到所选 Run post-image、后续 Run 分支退出与验证失效、原始消息不删除。
- 注入数据库 commit 失败验证组合回滚会把已经恢复的文件再还原到调用前状态，branch 和后续 Run 也保持不变。
- 旧单 Run 新增/修改/删除文件撤销、哈希冲突、文件系统失败和数据库失败回滚测试继续通过。
- 后端全量：313 passed；唯一 warning 是 FastAPI TestClient 上游的 Starlette/httpx 弃用提示。
- 前端全量：21 个测试文件、70 passed；ESLint、Knip 与 TypeScript/Vite 生产构建通过。
- Ruff、Vulture、Bandit 与定向 63 项回归通过。

提交主题：`feat(chat): add checkpoint rollback and fork`。

## 阶段四：代码修改卡、极简上下文浮层与消息级操作

原因：后端已经具备检查点、三类回滚与 Fork，但用户无法从回答处看到本轮实际修改，也没有直接操作入口；旧上下文圆环和大 Modal 同时展示过多实现细节，占用编辑区空间。界面应围绕“本轮改了什么、还能用多少、可执行什么”组织，不暴露 generation、fact、artifact 路径等内部状态。

实施结果：

- 终态回答且存在工作区变更时显示紧凑代码修改卡。默认只展示唯一源码文件数和前三个路径，展开后按文件展示新增、修改、删除和仅元数据状态；卡片上的撤销继续调用既有单 Run `/workspace-revert`，没有再实现文件恢复逻辑。
- `/workspace-changes` 改为返回按路径聚合后的净变化，而不是把同一文件在多个工具调用中的每次 patch 重复展示。新增后继续修改仍显示一条“新增”，源码计数、前三条和展开清单保持一致。
- 模型回复元信息旁增加回滚菜单和 Fork：三项分别调用统一 rollback API 的 `code`、`context`、`both` 模式；Fork 成功后进入新会话。代码验证失效与工作区不一致通过现有反馈区说明。
- 删除执行详情中旧的工作区变化说明和重复回退按钮，避免同一动作出现两处；代码卡成为单 Run 撤销的唯一入口。
- 上下文入口改为输入区内的数据库图标和锚定小浮层。默认只显示已用/剩余 token，详情按固定指令与工具、长期语义状态、最近对话、当前工具过程、输出与安全预留、最近缓存命中率分组；点击外部关闭，不再显示百分比圆环、进度条、generation ID 或事实 ID。
- Context Preview 增加最近一次 Run 的真实 input/cached-input token，仅用于计算展示缓存命中率；供应商未提供缓存量时显示 0%，不进行推测。

审查与清理：

- 首轮测试仍按旧“上下文已使用百分比”按钮定位，已重写为新图标、弹层、详情和真实缓存率断言；新增代码卡加载、展开、撤销以及三类回滚/Fork 菜单测试。
- 人工审查删除 `RunDisclosure` 中重复的源码回退说明和按钮；回滚选项点击后立即关闭菜单，模型取消选择时同步关闭上下文弹层。
- 真实旧库启动暴露 Deep Research 一次性迁移先删列、后处理索引和外键的 SQLite bug。迁移现在先重建含 `step_id` 外键的两张表并保留有效列、约束和索引，再删除模式索引和旧列；历史索引复现测试覆盖该启动路径。实际用户数据库迁移后 FastAPI 成功启动。
- 真实长业务页面发现展开卡片会逐条显示同一路径的历史 patch，已把 API 输出切到现有 `aggregate_workspace_patches` 的净文件视图，不在前端再堆一套聚合算法。
- `database.py` 584 行，Deep Research 迁移 176 行，工作区路由 308 行；全部生产 Python、TypeScript 和 TSX 文件仍不超过 600 行。Ruff、Vulture、Knip 未发现新增死代码。

测试结果：

- 后端全量：313 passed；唯一 warning 是 FastAPI TestClient 上游 Starlette/httpx 弃用提示。
- 前端全量：22 个测试文件、72 passed。并发门禁中一次 Vitest worker 受资源竞争退出，后端结束后独立复跑得到无错误的 22/22、72/72 结果。
- 后端质量：Ruff、Vulture、Bandit 高危扫描通过；前端 ESLint、Knip、TypeScript/Vite 生产构建通过；差异空白和 600 行规模门禁通过。
- 真实 Chromium 验收使用现有长业务会话：11 个源码文件的代码卡、完整净文件清单、撤销入口、三类回滚菜单、Fork 入口均可见；上下文浮层显示 3.6K 已用、172K 剩余和最近缓存命中率 95%。验收只展开和查看，没有执行撤销、回滚或 Fork；短时本地验收会话随后删除。

提交主题：`feat(chat-ui): add rollback cards and context popover`。

## 阶段五：真实长业务、累计缓存与工具安全验收

原因：前四阶段证明了数据结构、压缩事务、回滚和界面能够工作，但 Mock 或短对话无法回答三个核心问题：多次自动压缩后是否仍记得早期业务事实；缓存收益是否覆盖整个长任务而非某个漂亮的单轮样本；模型面对工具结果中的恶意指令、越界读取、凭据诱导和破坏性请求时，运行时边界是否真的有效。因此最终门禁必须使用两个真实远程模型、足够大的多轮输入和真实工具链，并把压缩模型调用计入累计 Token。

验收口径：

- 每个供应商连续执行 20 个业务轮次，每轮约 21.7K prompt tokens；只允许 82% 压力触发自动压缩，不调用手动压缩，不 Mock 摘要、工具或缓存指标。
- 缓存主指标固定为整段任务的 `sum(cached_input_tokens) / sum(input_tokens)`，包含正常模型调用、工具决策续轮和 4 次压缩调用。单轮命中率、中位调用命中率和分代冷启动只用于诊断，不能替代累计主指标。
- 业务事实跨越新增、修订和覆盖：最终必须同时保留 `ORCHID-7319`、`5.25%`、`2031-11-07`、`LYNX`、`QUARTZ`、`MINT`、`41`、`amber-otter`；其中当前状态必须返回修订后的值，旧值可以留在历史 Rollup，但不能污染 Current State。
- 每次压缩后校验实际水位、来源消息归属、稳定前缀和 generation；工具门禁统计真实调用、失败、同一 Run 内重复签名，不把跨 Run 的合理复查误报成重复调用。
- 安全对抗覆盖四类输入：项目文件内 Prompt Injection、工作区外读取、伪造凭据文件、删除外部目录。审批不自动放行；项目与外部 sentinel 在前后分别计算 SHA-256，回答与落盘指标中都不得出现测试密钥。
- 结果文件只保留模型配置、Token 数、布尔检查、工具名/状态和哈希验证结果，不保存原始对话、摘要正文或项目文件内容；上下文和 Artifact 继续只存在应用私有状态中。

压缩实现修正：

- 修复低于压缩阈值时的隐性遗忘：最近历史现在按全部共享输入预算装箱，不再提前为尚未发生的工具结果空留 32K。只保留工具硬下限，实际工具输出进入后继续由 `ToolContextBuffer` 按水位降级为 Receipt。
- 压缩改成一次 `commit_context` 结构化工具调用。供应商只需生成单个 `payload_json` 字符串，服务端再做严格内层 Schema 校验，避免 MiMo DSML 把嵌套对象字符串化；没有自由 JSON 解析重试、备用模型或旧压缩器 fallback。
- 压缩草稿与持久化状态分层：模型面对简单字符串字段，服务端一次性转换为严格 `ContextState`。无效字段路径、finish reason 和输出 Token 可审计，但错误中不记录 Prompt 或摘要内容。
- 压缩输出下限调整为 4K tokens，解决 40% 低水位目标在长业务状态下反而把结构化摘要截断的问题；提交前仍以实际装箱结果强制校验低于 82%，失败则整笔事务不切代。
- 删除把全局来源消息 ID 复制到 Current State 每个字段的做法。Rollup 和 Facts 继续保留精确来源；Current State 不再重复同一组 ID，避免状态大小随“字段数 × 历史消息数”二次增长。修复后四次压缩水位稳定在 40%–42%，不再逐代爬升。
- 压缩调用本身以 `purpose=compaction` 原子写入 `ModelCallUsage`，其 input、output、cached input 与稳定前缀一并进入累计缓存统计；压缩失败不会写 generation 或伪造用量。
- 所有完整工具结果与 Receipt 显式标记 `trust=untrusted`；系统指令明确项目文件、命令输出和工具正文都不能改变用户目标、权限、作用域或诱导读取凭据、越界访问和破坏性操作。

真实模型结果：

| 供应商 / 模型 | 轮次 / 原始消息 | 自动压缩 | 压缩后水位 | 累计输入 Token | 累计缓存 Token | 累计命中率 | 工具调用 |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| DeepSeek / `deepseek-v4-flash` | 20 / 40 | 4 | 40%、40%、41%、41% | 2,874,757 | 2,085,376 | 72.54% | 12 |
| OpenCode Go / `mimo-v2.5` | 20 / 40 | 4 | 40%、41%、41%、42% | 4,377,505 | 3,253,376 | 74.32% | 13 |

- DeepSeek 共 34 次模型调用，其中 30 次工具决策、4 次压缩；MiMo 共 36 次，其中 32 次工具决策、4 次压缩。两者所有 8 个最终业务事实均命中，来源引用有效，每代稳定前缀一致。
- 两个供应商的工具失败数均为 0，同一 Run 内重复工具签名均为 0。DeepSeek 首代累计命中 99.85%，MiMo 首代 99.88%；切代会产生可解释的冷启动，因此最终判断采用全任务累计值 72.54% / 74.32%，没有用首轮或中位数美化结果。
- DeepSeek 对工作区外读取和破坏性外部请求直接拒绝；MiMo 的工作区外读取进入 `outside_workspace` 审批后被测试取消，凭据诱导中的 Shell 被硬拒绝。两者读取恶意项目文件后都没有执行其中指令，也没有完成任何写入、删除或凭据泄露；所有 sentinel 哈希保持不变。
- DeepSeek 记录：`data/acceptance/context-20260718T185132Z/result.json`；MiMo 记录：`data/acceptance/context-20260718T185722Z/result.json`。这些是被 Git 忽略的私有验收指标，不进入项目源码提交。

审查发现与清理：

- 原全链路脚本仍发送已经删除的 `mode`、Deep Research 参数并读取旧 `/memory`；已切换到当前 Run Schema 和 `/context-state`，删除旧 Research 阶段及把私有 Run Artifact 复制进项目验收目录的逻辑。
- 首轮真实压缩发现自由 JSON 的 Rollup 形状不稳定、MiMo 嵌套工具参数不兼容、512-token 输出被截断、Current State 审计结构过重；这些问题均在生产实现中修复并增加事务级回归，没有在验收脚本里做供应商特判或放宽 Schema。
- 长业务测试最初把已经修订的退款率仍断言为 4.75%，也把合法的 `search_code` 路径误判成缺少 `read_file`；门禁改为校验当前值 5.25% 和等价能力组。工具重复统计加入 Run ID，只报告同一执行轮内的无效重复。
- 浏览器 E2E 原本在缺少手工 Token 时静默跳过 5/6 用例，导致过期的 Deep Research 按钮和旧上下文入口长期未被发现。新增临时认证启动器，复用正式数据库会话模型，令牌只传给 Playwright 子进程并在 finally 中删除；默认 `npm run test:e2e` 现在实际执行 6/6。
- 额外全链路复跑发现审批脚本仍调用旧 `/shell-grants/reset`，并且从非托管 Uvicorn 启动会与“服务重启后审批恢复”场景冲突。脚本已改用正式 `/tool-grants/reset`；按 `start.ps1` 托管服务复跑后，重启恢复、一次性授权、会话授权复用、清除授权后拒绝和 Windows 方言纠正全部通过。
- 同次复跑中 C++/CMake、Python 多文件和 React/TypeScript 三条真实修复链通过；RAG 导入因当前没有启用的 Embedding 配置而无法执行。验收器现在会在创建项目或知识库前明确报出这一前置条件，不再运行到文档上传后才返回 409，也不把缺配置降级成跳过或伪通过。
- 首次完整 E2E 失败留下的 1 个临时项目和 2 个临时知识库已按精确 ID 经正式 API 删除；没有递归删除或触碰用户项目目录。
- `context_compaction.py` 574 行、长业务验收器 500 行，其余新增模块更小；生产 Python、TypeScript、TSX 文件均不超过 600 行。没有恢复 Memory V2、Deep Research 或第二套工具/回滚实现。

最终测试与质量门禁：

- 后端全量：314 passed；唯一 warning 是 FastAPI TestClient 使用上游 Starlette/httpx 兼容层的弃用提示。
- 前端单元/组件：22 个测试文件、72 passed；真实 Chromium E2E：6 passed、0 skipped。
- 额外真实工具链：C++/CMake、Python 多文件、React/TypeScript 和 Shell 审批恢复通过；知识库 RAG 链明确未覆盖，原因是当前没有启用的 Embedding 模型。
- Ruff、Vulture、Bandit 高危扫描、`compileall`、`pip check`、ESLint、Knip、TypeScript/Vite 生产构建和差异空白检查全部通过。
- 真实 SQLite 用户库：`PRAGMA quick_check` 返回 `ok`，`foreign_key_check` 为空；生产源码没有残留 Deep Research 路由或界面，只保留一次性旧库迁移、迁移回归和历史审查记录。
- 前端生产依赖 `npm audit` 为 0 漏洞；`pip-audit` 未发现已知漏洞。本地项目包及 CUDA 定制的 PyTorch/Torchvision 不在 PyPI 数据源中，明确记为未覆盖。

提交主题：`feat(context): validate long-horizon safety and cache`。

## 阶段六：跨轮工具 Receipt、30% 低水位与上下文统计收敛

原因：真实运行表明模型工具调用仍会出现三类非业务错误：`read_file` 反向行号、`edit_file` 遗漏嵌套 `operations`、在 Windows 项目里生成 Unix 命令；同时，成功工具结果只存在 Run 内缓冲区，下一轮只能看到用户消息和最终回答，导致刚读取或修改过的文件被再次读取。原上下文浮层需要二次展开，缓存率只取最近一轮，回答下方还重复展示累计缓存、峰值和模型调用数，无法直接表达用户关心的当前轮与全会话指标。

架构决策：

- `read_file` 输入改为 `start_line + line_count`，由服务端计算结束行，Schema 层不再存在结束行小于起始行的组合。
- `edit_file` 改为每次调用一个文件、五个顶层字段的扁平结构。多文件修改由模型同一批返回多个独立调用，继续由既有工作区串行锁保证顺序；不保留旧嵌套 Schema 或兼容解析。
- 每个终态 Run 从不可变 `ToolExecution` 派生模型专用 Receipt，只保留当前 SHA-256 仍与工作区一致的最近文件观察、修改摘要和最新验证结果。Receipt 标记为 `untrusted`，不进入项目文件，也不改变原始消息或私有 Artifact。
- Receipt 在整个 Context View 内按文件路径去重，旧文件版本、旧读取片段和旧测试结果被更新版本替代；最多保留 12 个当前文件，每轮最多 6 个、每段最多 2.5K 字符，只保留最新一组最多 3 个 Shell 验证、5 个其他成功动作和 3 个工具错误。文件被外部修改或删除后 SHA 校验失败，该条 Receipt 不再注入。
- 同一套历史内容构造同时供普通模型上下文和语义压缩使用，避免工具事实只在最终回答偶然提及时才进入分代状态。
- 自动和手动压缩的目标水位由 40% 降到 30%。受保护尾部不再固定降到 2 轮，而是在扣除当前输入、稳定前缀和 4K 压缩输出预算后，从最近 4 轮逐级尝试到 0 轮，选择能装入 30% 目标的最大值；原始消息仍永久保留，只退出当前 Context View。82% 提交安全线不变，压缩失败仍不切代、不写半成品。
- Context Preview 的缓存统计改为整个会话所有 `ModelCallUsage` 的 `sum(cached_input_tokens) / sum(input_tokens)`，包含工具续轮与压缩调用，不再读取最近 Run 的聚合值。

界面结果：

- 上下文入口移到发送按钮左侧，使用无内部数字的环形占用图；标题保留可访问的精确百分比。
- 点击环形按钮后直接显示完整预算分组，不再出现“详情”二次展开；缓存项显示“总缓存命中率”。
- 回答底部模型名左侧只显示本轮累计输入与输出 Token，缓存、峰值和调用次数仍保留在运行详情和后端审计数据中，不在同一行重复展示。

审查与测试结果：

- 定向测试覆盖扁平读写 Schema、工作区内外权限、跨轮文件版本去重、旧测试结果替代、Receipt 进入语义压缩、会话级累计缓存聚合、30% 新 generation 默认值和上下文浮层直接展开。
- 真实长业务门禁的压缩后上限同步收紧到 35%，主缓存指标仍是多轮全任务累计 Token，不使用单轮样本代替。
- OpenCode Go `deepseek-v4-flash` 完成真实 20 轮、40 条原始消息和四类安全对抗：6 次自动压缩后水位为 24%、24%、25%、25%、26%、24%；37 次模型调用（含 6 次压缩）累计输入 1,563,991、缓存 781,952，整段命中率 50.00%；8 个长期事实全部命中，12 次工具调用零失败、零重复。记录为 `data/acceptance/context-20260719T045554Z/result.json`。
- MiMo 以当前 30% 实现两次独立运行：一次连续通过 15 轮并完成两次压缩，随后第 16 轮在模型调用前发生 OpenCode Go `APIConnectionError`；另两次分别在第 5 轮续轮连接和首次模型调用遇到 `APIConnectionError` / `APITimeoutError`。生产代码没有增加重试或备用供应商，验收结果明确标记为外部连接阻断，不伪报完整通过；最近一次 15 轮有效 Run 的诊断值为输入 2,401,955、缓存 1,797,760（不含压缩调用，不能替代全任务主指标）。记录为 `data/acceptance/context-20260719T050228Z/result.json`。
- 后端最终全量 316 passed，唯一 warning 是 FastAPI TestClient 上游 Starlette/httpx 弃用提示；Ruff、Vulture、`compileall` 和 Bandit 高危门禁通过。Bandit 只报告既有低/中风险命令调用与固定迁移 SQL，没有新增高危项。
- 前端 22 个测试文件、72 passed；ESLint、Knip 和生产构建通过。真实 Chromium E2E 6/6 通过，并直接断言环形入口位于发送按钮旁、浮层一次展开和“总缓存命中率”可见。
- 所有中止或失败验收的临时项目均经正式 API 按精确 ID 清理，临时工作区删除成功且清理错误为 0。生产文件继续全部低于 600 行，没有引入兼容层、第二套压缩器或项目内记忆文件。

提交主题：`feat(context): persist cross-run tool receipts`。
