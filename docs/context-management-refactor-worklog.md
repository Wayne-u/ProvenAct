# 上下文管理重构工作记录

## 目标与不变量

- 同一 `ContextGeneration` 内，模型可见消息只追加、不回写；工具 Schema 保持固定。
- 只有 L3 Generation 压缩可以降低模型可见上下文水位。
- 大型工具结果第一次进入模型前即确定稳定投影，完整内容写入可校验 Artifact。
- 自动 L3 在输入预算仅剩 20K 时触发，回落硬上限取输入预算 30% 与 48K 的较低值，
  并支持同一 Run 内继续执行。
- 长期语义状态由 L3 维护，不再周期调用独立 Session Memory。

## 提交与质量流程

每一步依次执行：实现、审查职责边界、删除冗余、定向测试、Ruff/前端静态检查、
`git diff --check`、更新本文档、独立提交。非必要生产文件不超过 600 行。

## 已完成

### 0. 用户改动基线

- 提交：`0663939 chore: checkpoint current skill and tool context changes`
- 范围：Skill 激活注入、Skill 路径与 Shell 约束、工具状态与输出保留改动。
- 验证：50 个定向测试通过，Ruff 通过，`git diff --check` 通过。

### 1. L0 稳定工具结果投影

- 单结果模型可见上限调整为 12K tokens，单批累计上限为 48K tokens。
- 超出实际首次暴露额度的完整结果强制写入 Artifact，而非只按固定单结果上限判断。
- Artifact 投影中的正文预览限制为约 2,000 字符；完整内容继续通过
  `read_tool_output` 分页读取并校验 SHA-256。
- 投影正文直接存入 ToolLoopState/检查点，恢复后复用原字节，不重新计算历史投影。
- 结构：新增 `runtime/tools/projection.py` 承担预算与首次投影；工具循环保持在
  600 行以内。
- 验证：104 个工具、Artifact、聊天与恢复定向测试通过；Ruff、Vulture
  （90% confidence）和 `git diff --check` 通过。

### 2. 固定 Schema 与追加式 Run 提示词

- 同一 Run 始终发送完整工具 Schema；显式知识首轮与 Skill 权限改由运行时计划过滤和
  `SkillToolGuard` 执行，不再通过删减 Schema 表达权限。
- Skill 激活只在工具组末尾追加内部 user 上下文，不再重算 Schema token、稳定前缀或
  修改既有消息。
- 达到工具调用/轮次上限后直接退出工具循环，交给隔离的执行账本答复调用收尾，不再在
  原循环中以空 Schema 或动态 system 消息重试。
- 新增 `runtime/tools/prompt_lineage.py`：逐请求校验工具 Schema 哈希、旧消息前缀哈希、
  消息数量和输入水位；L3 之外的上下文下降会明确失败。
- 删除原循环内收尾指令与相关纠错分支，共减少 90 行以上生产逻辑；所有修改生产文件
  均不超过 600 行。
- 验证：完整后端测试 470 passed、3 skipped；Ruff、Vulture（90% confidence）和
  `git diff --check` 通过。

### 3. 统一 L3 Generation 引擎与水位

- 自动 L3 改为模型实际输入预算的 90% 触发、35% 回落目标：
  162K 输入预算对应 145,800/56,700，216,320 对应 194,688/75,712。
- 删除原来以触发线作为压缩目标的逻辑；压缩后实际请求高于 35% 目标会回滚，不再接受
  “压了但水位仍高”的 Generation。
- 最近完整原始轮次按 16K token 预算保护，压缩输出上限固定为 12K；固定前缀、最近原文
  和最小 4K 语义状态无法容纳于目标时明确失败。
- 压缩前压力测量补齐 Skill 完整 Schema、Skill 目录/激活正文和 Guard allowlist，
  与实际下一 Run 的固定上下文保持一致。
- `ContextGeneration` 新增来源 Run/工具组、触发 token、目标 token 审计字段；迁移、
  检查点、Fork 和回滚同步保留这些字段。
- 将压缩提示词、Schema 和输出解析拆到 `context/compaction_prompt.py`；生产文件均低于
  600 行。
- 验证：完整后端测试 472 passed、3 skipped；12 个 L3 专项测试覆盖严格低水位回滚；
  Ruff、Vulture（90% confidence）和 `git diff --check` 通过。

### 4. 同一 Run 主动 L3 Epoch

- 工具循环只在完整工具组提交后测量模型可见输入；90% 水位以下只追加并持久化 raw
  工具组，不再更新 Session Memory，也不再把旧组改写为 receipt。
- 达到 90% 时，在原 `ConversationRun` 内创建新的 `ContextGeneration`，原子更新
  `generation_id` 和 `context_epoch` 后继续同一个工具循环；没有创建隐藏 Run。
- 每次 L3 保留最近约 16K tokens 的完整工具组，旧组、历史原文和已有语义状态合并为
  新的 current state/rollup；压缩后模型可见输入必须低于压缩前并不高于 35% 目标。
- 新增 Run 级 `initial_generation_id`、`context_epoch`、`context_used_tokens` 和固定
  `tool_schema_hash`；Generation 记录来源 Run、压缩至工具组、触发/目标/实际水位。
- epoch 切换会重置提示词 lineage 基线；同一 epoch 内仍强制消息前缀只追加、工具
  Schema 不变、模型输入水位不下降。
- 动态激活 Skill 的内部 user 正文若进入被压缩旧组，会转为新 epoch 的固定 system
  上下文，避免 Skill 指令在长运行中失效。
- 删除原 observer 中 160 余行 L1/Session Memory 编排；主动 L3 独立到
  `runs/context_epoch.py`，相关生产文件均低于 600 行。
- 验证：完整后端测试 473 passed、3 skipped；新增测试覆盖阈值前无模型调用/无水位
  下降、同 Run Generation 切换、Skill 正文保留和新 epoch lineage；Ruff、Vulture
  （90% confidence）和 `git diff --check` 通过。

### 5. L3-only 长期语义状态

- 删除独立 Session Memory 生成器、运行结束/审批前同步和跨 Run Handoff；长期目标、
  决策、约束与进度只由 L3 `ContextGeneration` 的 current state/rollup 维护，不再
  周期增加模型调用。
- `ContextTail` 只允许完整 raw Assistant Tool Calls/Tool Results 组；删除 tail state、
  L1 compact、历史 receipt 和失败工具组特判。无真实工具调用的旧 receipt 组会被拒绝。
- L0 Artifact 继续通过 `render_tool_payload` 生成首次稳定投影，它不改写已进入模型的
  历史消息，也不会造成 L3 前水位下降；最终审计删除了无生产调用的旧
  `render_tool_receipt` 及其自指测试。
- 删除 Run 的 Handoff 数据库字段、预算/API/UI 分类和旧调参项；检查点摘要改为
  Generation、消息边界与 raw tail 的组合，不再包含独立 memory/handoff。
- 新增一次性 L3-only 迁移：取消无法安全续跑的旧 active Run，清理旧 tail state 与
  receipt 组，保留 ToolExecution/Artifact 审计，并重算检查点摘要。
- Fork 不再复制 Handoff；同时修复了 Fork 重算 tail token 时遗漏内部 Skill 消息的
  同域缺陷。
- 净删除 2,128 行；所有修改生产文件均不超过 600 行。
- 验证：完整后端测试 449 passed、3 skipped；完整前端 23 个文件、97 个测试通过；
  TypeScript 构建、ESLint、Knip、Ruff、Vulture（90% confidence）和
  `git diff --check` 通过。

### 6. 权威上下文 API 与 Epoch/水位展示

- Run API 暴露当前/初始 Generation ID、`context_epoch`、最近一次实际模型输入 token、
  固定工具 Schema 哈希；前端流式 Run 快照可直接反映同一 Run 内的 epoch 切换。
- 预算 API 区分分类估算 `used_tokens` 与活动 Run 的实际 `model_visible_tokens`；顶部
  水位环和剩余量使用后者，分类明细仍保持互斥且可核对。
- API 根据当前模型 profile 的真实输入上限返回 L3 触发/目标 token 及实际百分比；手动
  compact 响应也返回同一对水位，不再由客户端猜测阈值。
- 上下文详情新增“当前模型输入”“L3 触发水位”“L3 回落目标”和
  `Context Epoch`；Generation 编号继续保留。
- 删除预算内部不再使用的旧 `remaining_tokens` 派生字段；剩余量只在 API 边界按权威
  水位计算，没有增加第二套阈值逻辑。
- 验证：完整后端测试 449 passed、3 skipped；完整前端 23 个文件、97 个测试通过；
  TypeScript 构建、ESLint、Knip、Ruff、Vulture（90% confidence）和
  `git diff --check` 通过。

### 7. 同一 Run 两次自动 L3 长业务验收

- 新增确定性服务级端到端场景：通过正式 Run 创建、真实 `read_file`、L0 投影、
  ToolRuntime、observer、L3 模型协议、Generation 提交和最终答复完整链路，连续核对
  大型业务分片；没有直接调用压缩函数，也没有修改生产 90%/35% 阈值。
- 业务分片依据当前单工具首次投影上限生成，保证完整 raw 结果进入模型而非 Artifact
  预览；验证了工具投影配置变化时仍按真实模型可见字节施压。
- 同一个 `ConversationRun.id` 内产生两个 `active_pressure` Generation，
  `context_epoch` 最终为 2；两次均满足 `before_tokens >= trigger_tokens`、
  `after_tokens <= target_tokens` 和 35% 目标，父 Generation 串联且来源 Run 不变。
- 第二次 L3 输入必须包含第一次保存的 ALPHA 长期约束和第一阶段里程碑；最终模型输入与
  Generation current state 同时包含 ALPHA、第一/第二阶段里程碑，证明没有依赖已删除的
  Session Memory 仍可长期延续语义。
- 每个 epoch 内实际模型可见 token 单调不降，只在两次 L3 边界下降；所有普通工具决策
  的完整 Schema 哈希与稳定前缀哈希均唯一，仅首个请求记录冷启动，L3 没有破坏固定前缀。
- 模型调用审计只包含 `tool_decision` 与恰好两次 `compaction`，没有 Session Memory、
  Handoff 或隐式 Run。
- 验证：专项端到端测试通过；完整后端测试 450 passed、3 skipped；Ruff、Vulture
  （90% confidence）和 `git diff --check` 通过。新增文件 260 行。

### 8. 最终结构、冗余、配置与文档审计

- 对照 `pengchengneo/Claude-Code` 当前说明复核多级术语：`CACHED_MICROCOMPACT`、
  `REACTIVE_COMPACT`、`CONTEXT_COLLAPSE` 和 Session Memory 是分别受 feature flag/
  远程门控的能力，不代表每个外部会话固定串行执行所有层。本项目按已确认不变量保留
  L0 稳定投影与 L3 Generation，明确不加入阈值前改写历史的 MicroCompact。
- 删除无任何生产调用的 `render_tool_receipt` 及其自指测试；生产路径已不存在 receipt、
  Session Memory、Run Handoff、L1/L2 compact 或被删除模块的 import。
- 清理 `.env.example` 和本机 `.env` 中失效的 13K reserve、hot tail 与 memory 参数；
  当时本机有效值为单工具投影 8K、L3 90%→35%、最近 raw 16K、压缩输出上限 12K。
- 修复 L3 配置可设为“目标水位不低于触发水位”的缺陷；现在启动配置校验会明确拒绝，
  不静默调换或修正。
- README 与 ARCHITECTURE 补充现行不变量；旧四级/82%→30% 审阅文档和 Skill 演进记录
  标记为历史资料，避免与当前运行时混淆。
- 全部生产文件均不超过 600 行；最终改动继续净删代码，没有增加 fallback、旧格式双读
  或第二套阈值实现。
- 最终验证：后端 450 passed、3 skipped；前端 23 个文件、97 个测试通过；
  TypeScript 构建、ESLint、Knip、Ruff、Vulture（90% confidence）和
  `git diff --check` 全部通过。

### 9. Fork/Revert 复验与后端测试瘦身

- 复查 Fork、单次源码撤销以及 context/code/both 三种回滚的服务实现，重点核对项目写
  串行化、活动分支限制、检查点摘要校验、Workspace 两阶段回退、数据库提交失败反向
  恢复、Artifact 克隆归属和提交失败清理；未发现需要修改生产代码的缺陷。
- 后端定向复验 20 项通过，覆盖 Fork 后消息/Run/Artifact 重映射、源会话删除后的
  Artifact 独立可读、代码与上下文分轴、CAS 冲突、检查点篡改、文件系统冲突以及数据库
  提交失败；连同整理后的 ToolContext/ToolStop 共 26 项通过。
- 前端 Fork/回滚入口、撤销按钮和代码改动展示 19 项通过，确认三种回滚模式、Fork
  回调以及只展示可撤销源码，不把构建/二进制产物作为撤销目标。
- 按长期跳过、重复覆盖、旧 Session Memory/Handoff 架构和纯实现细节四类清理测试：
  删除真实网络 smoke、摘要哈希/公式、重复 workspace reader 和重复 ToolLoop 停止
  用例；保留证据停滞与 terminal tool 两个独有停止契约。
- 将剩余 ToolContext 不变量从混杂的 `test_run_runtime.py` 移入
  `test_tool_context.py`；删除重复的 schema/迁移/预算快照与旧 Handoff 用例，并同步
  移除失效的 `live` pytest marker。
- 后端测试文件由 70 个降为 66 个，显式测试由 405 个降为 388 个，删除 17 个测试和
  约 600 行测试代码；权限、安全、并发、迁移、恢复、Fork/Revert 与两次自动 L3 验收
  均未删减。
- 最终验证：后端 436 passed、无 skip；前端 23 个文件、97 个测试通过；TypeScript
  构建、ESLint、Knip、Ruff、Vulture（90% confidence）和 `git diff --check`
  全部通过。

### 10. 固定触发余量与绝对回落上限

- 自动 L3 触发线改为有效输入预算减固定 20K；162K/216,320 输入预算分别在
  142K/196,320 触发，不再随模型窗口固定使用同一百分比。
- 回落硬上限改为 `min(输入预算 × 30%, 48K)`；上述两个输入预算均以 48K 为上限。
- 最近原始轮次和活动工具组不再拥有高于回落目标的保护权：只有能够与固定上下文、
  序列化余量及最小语义输出共同放入硬上限的完整尾部才原样保留，其余完整组并入
  同一次 L3 摘要，不截断已经进入模型的工具调用/结果对。
- 对照 Claude Code、Codex、Gemini CLI 和 OpenCode 后保留现有 L0 Artifact 投影；
  L3 尾部采用预算反向选择，并在提交前继续以实际模型可见 Token 校验硬上限。
- 上下文面板直接显示“剩余 20K”触发条件和绝对回落硬上限，避免把不同窗口下的派生
  百分比误当成配置。
- 验证：后端 435 passed；前端 23 个文件、97 个测试通过；两次自动 L3 长业务验收、
  TypeScript 构建、ESLint、Knip、Ruff、Vulture（90% confidence）和
  `git diff --check` 全部通过。

### 11. 真实 API 双 L3 压力验收（2026-07-27，暂停）

- 使用浏览器相同 HTTP API、OpenCode Go `deepseek-v4-flash`、真实 `read_file` 和
  `frontend-design` 手动激活运行；没有替换 ModelClient。200K Profile 首次运行的活动
  水位为 37.7K → 68.2K → 98.6K → 129.1K → 159.6K，L3 前单调上升，普通调用
  `prefix_hash` 保持一致。
- 200K 运行在首次 L3 提交时发现真实外键缺陷：模型已返回合法压缩状态，但
  `ContextFact` 与其新 `ContextGeneration` 同批 flush。活动路径现已与手动 L3 对齐，
  先落库 Generation 再写 Segment/Fact；现有活动 Epoch 测试增加非空 Fact 覆盖。
- 为控制成本，后续使用同一真实模型的隔离 128K Profile：有效输入 92,160，固定剩余
  20K 后触发线 72,160，目标 27,648。第二次运行在 81.1K 触发，但模型返回 12 个
  `active_files`，超过 Schema 的 5 项上限并导致 Run 失败；当前工作树已加入确定性上限
  规范化，相关压缩测试 14 项通过。是否改为基于真实访问序列的 LRU/MRU 尚未实施。
- 第三次运行连续两次将约 81–82K 压到约 8.5–8.7K，证明固定触发余量和压缩后硬上限
  生效；`frontend-design` 在 Run 中持续激活，所有真实 epoch 内固定前缀一致，未产生
  Session Memory 调用。
- 长期任务语义没有通过：活动压缩 Prompt 未向摘要模型提供当前用户消息，摘要器依据
  已读取工具结果把原始 22 份任务误写成“只处理 1–12”。随后 Agent 重复读取前 12 份，
  最终产生 60 次成功和 12 次被拒绝/失败的 `read_file`，缺失 13–22，累计触发 5 次
  L3；在产生更多无效成本前已通过正式取消 API 停止 Run。
- 审计还发现 `ModelCallUsage.generation_id` 在 L3 后批量持久化时会把触发压缩前的最后
  一次普通调用归到新 Generation，造成报表内的伪锯齿；实时 Run 水位和运行时
  prompt-lineage 校验仍显示每个真实 epoch 内单调增长。该归属缺陷尚未修复。
- 脱敏记录：
  `data/acceptance/context-pressure-20260727T024200Z/result.json`、
  `data/acceptance/context-pressure-20260727T025033Z/result.json` 和
  `data/acceptance/context-pressure-20260727T025310Z/result.json`。
- 按要求暂停：未进入 Actual Budget 真实业务阶段，当前阶段一未通过，因此未提交本轮
  工作树修改。

### 12. Token 工作集与阶段一复验（2026-07-27）

- 删除 `active_files` 的 5 文件 Schema/运行时硬限制，改为 1K token 工作集预算；未溢出
  时完全保持摘要模型顺序，只有溢出时才按已修改文件、真实访问 MRU、模型原顺序选择，
  不在 L3 前改写历史或引入 MicroCompact。
- `active_files` 只承担下一动作工作集，完整已读历史进入 progress、rollup 和 file facts；
  `ContextRollup.active_files` 因与 current state 重复而删除。Revert 继续单独保留最多 5 个
  `workspace_reread_paths`，这是即时重读清单，不是长期工作集限制。
- 活动 L3 摘要输入现包含当前用户消息；压缩后的语义消息明确以 completed/passed/
  key_findings 为检查点，从 next_action/in_progress/open_issues 继续。L3 后只允许先处理
  尚未访问的 active files；精确重复读取旧 Epoch 的同一文件时返回短缓存回执，不重新
  注入已被压缩的完整正文。
- 修复两项真实运行缺陷：新 Generation 先 flush 后再写 Fact，避免外键失败；触发 L3 前
  先持久化普通调用 usage，压缩调用才归入新 Generation，避免报表产生伪锯齿。
- 重新执行浏览器同路径 HTTP API、OpenCode Go `deepseek-v4-flash`、真实工具和用户级
  `frontend-design` Skill 的 22 文件任务。Run 成功完成，21 次模型调用、35 个计费工具
  调用，生成 25,058 字节 `delivery/index.html`，全部 22 个 semantic-key 均在最终
  manifest 中。
- 正好发生两次自动 L3：81,061 → 8,738 tokens、83,636 → 20,266 tokens，均在固定
  72,160 触发线之后，且低于 27,648 硬上限；第二次 L3 后继续单调增长到 36,097，未
  触发第三次压缩。
- 第一次 L3 后模型曾尝试重复读取旧文件，运行时用短控制结果拒绝，未执行或重新注入
  正文；随后按检查点读取 13–22 并完成交付。每个真实 Epoch 内 tool-decision 输入单调
  增长且只有一个 `prefix_hash`，没有阈值前锯齿或稳定前缀恶化。
- 第二次 L3 的精简 state/rollup 没有重复枚举所有 key，但 `active_fact_ids` 完整继承
  22 个事实，包含最早 `ALPHA-LEDGER-7F31` 和最后 `OMEGA-RELEASE-C9D0`；最终产物也
  包含全部 key。Run 全程没有 Session Memory 调用，Skill 保持激活。
- 运行时载入的旧验收评分器把交付文件读取也计入“必须恰好 22 次”，并把完成全部简报
  后的只读验证 shell 误判为绕过读取，因此原始 wrapper 标记 failed；对同一不可变轨迹
  按完整语义层（state + rollup + active facts）和读取集合复评后，14 项检查全部通过。
  记录位于 `data/acceptance/context-pressure-20260727T033629Z/result.json`。
- 最终验证：上下文、回滚和工具循环定向测试 57 passed；后端全量 437 passed；Ruff、
  Vulture（90% confidence）、脚本编译和 `git diff --check` 通过。所有生产文件不超过
  600 行。按阶段约定，本轮未进入开源项目真实业务验收。

### 13. Priority-MRU 作用域复审（2026-07-27）

- 排序只在 L3 输出的 `active_files` 超过 1K token 工作集预算时执行；预算内保持摘要模型
  的去重后原顺序。证据只来自已成功完成的 `read_file`/`edit_file`，并且只能重排模型
  已提议的路径，不能注入额外路径。
- 自动 L3 使用当前 Run 的证据，手动 L3 使用本次被摘要的已完成 Runs；它不修改 L3 前
  原始消息、工具组或稳定前缀，只影响新 Generation 的工作集。排序为已修改文件优先、
  访问 MRU 次之、模型原顺序兜底；`epoch_resume_paths` 允许处理任意待恢复路径，不把
  MRU 顺序变成强制执行顺序。
- 复审发现 Revert 曾只把受影响路径作为优先级证据，却未加入候选集，导致原本不在
  `active_files` 的回退文件不会进入工作集。现已恢复为“受影响路径 + 原工作集”后再按
  token 预算选择，并增加断言覆盖。
- 证据查询收窄为 `tool_name` 和 `arguments_json` 两列，长任务不再无谓加载完整
  `ToolExecution.result_json`；排序数据和行为保持不变。
- 验证：新增预算内顺序不变、证据不可注入路径以及 Revert 受影响路径进入工作集的
  边界覆盖；相关测试 29 passed，后端全量 437 passed，Ruff 与 `git diff --check`
  通过。

### 14. 项目根目录 AGENTS.md 支持（2026-07-27）

- 只加载项目根目录中精确命名的 `AGENTS.md`；不递归、不合并，也不接受 `agent.md`、
  `agents.md` 等名称。Windows 下通过精确枚举文件名避免大小写不敏感路径解析造成误载。
- 非空内容必须来自普通文件、采用 UTF-8 且不超过 32 KiB；空白文件视为未配置，符号
  链接、目录、超限或非法编码会以结构化的 `invalid_project_instructions`（422）明确
  拒绝，不增加名称、路径或编码兜底。
- 创建 Run 时把正文、SHA-256 和字节数快照进持久化 scope。上下文预览、初始运行、
  检查点恢复、重试、Fork 和 L3 后续 Generation 使用同一快照，不因运行期间文件变化
  改写稳定前缀。活动 Run 的预览同样读取已持久化版本。
- 项目规则作为固定 system 上下文计入输入预算；它只能约束代码、架构、测试和工作流，
  不能覆盖系统或用户指令，不能扩大工作区、工具、网络、审批和凭据权限。公开 Run API
  只返回路径、摘要和大小，不泄露正文；事件流记录已加载版本，便于验收追踪。
- 增加精确文件名、大小/编码边界、公开字段脱敏和运行期间内容不漂移覆盖。上下文与聊天
  定向测试 33 passed，后端全量 438 passed；Ruff、Vulture（90% confidence）和
  `git diff --check` 通过。Actual Budget 阶段二可以直接使用其根目录规则，无需修改
  上游仓库结构。

### 15. 带 AGENTS.md 的阶段一真实 API 复验（2026-07-27）

- 阶段一入口现会在隔离 Git 工作区根目录提交 375 字节 `AGENTS.md`，要求最终 HTML
  与回答保留唯一标记 `AGENTS-PERSIST-7C91`。自然用户 Prompt 完全不提项目规则，
  因而可以验证自动发现、Run 快照和跨 L3 执行，而不是 Prompt 复述。
- 有效样本继续使用 OpenCode Go `deepseek-v4-flash`、128K Profile、22 份约 5.8K-token
  简报和手动激活的 `frontend-design`。Run 成功完成，22 次模型调用、32 个计费工具
  调用，产出 17,129 字节 `delivery/index.html`。
- 根目录规则以 `AGENTS.md`、375 bytes 和 SHA-256
  `f3d378a8198b945f777abbef020690196d0d717f1f7cc6206046f93ebb57744a`
  固化进 Run scope。最终 `<body>`、可见审计摘要和最终回答均保留唯一标记，证明规则
  在两次 L3 后仍然生效；验收结果只保存路径、摘要和大小，不复制规则正文。
- 正好发生两次自动 L3：81,367 → 8,895 tokens、87,973 → 9,504 tokens；两次都在
  72,160 触发线后发生，且低于 27,648 硬上限。三个真实 Epoch 内的 tool-decision
  输入均单调增长且各只有一个 `prefix_hash`，没有 L3 前锯齿或固定前缀漂移。
- 22 份简报各发生一次真实读取，全部 semantic-key 进入交付物，最早与最晚约束以及
  6 个锚点都保留在第二次 L3 的 state、rollup 和 facts 组合中；未执行绕过工具，也没有
  Session Memory 调用，Skill 全程保持激活。
- 第二次 L3 后模型仍尝试重读 22 个旧 Epoch 路径。运行时全部返回短缓存回执，没有再次
  读取文件、注入正文或增加计费工具调用，但额外消耗 4 次模型决策。该行为不影响本轮
  语义与水位通过结论，作为成本观察保留；验收器已把含混的总 read count 拆为真实简报
  读取、旧 Epoch 尝试和交付验证读取，后续报告不再把三者混为一项。
- 第一次启动因外层短生命周期输出通道关闭而在打印进度时失败，隔离后端随后正常退出，
  未作为测试样本。有效脱敏结果位于
  `data/acceptance/context-pressure-20260727T042552Z/result.json`，全部 17 项原始检查
  通过。

### 16. 旧 Epoch 恢复成本与精确 Facts 修复（2026-07-27）

- 根因复审发现旧 Epoch 的“不要重读”只存在于标记为不可信的 tool result，模型会把每个
  回执理解成单文件状态并继续下一批。现在 tool result 只陈述“未重新读盘”的事实；每个
  Epoch 首次精确缓存命中时追加一次内部 user 恢复控制消息，携带 4K 字符固定预算内的
  既有路径账本。通知 epoch 随检查点序列化，不改写 L3 前消息或固定 system 前缀。
- 阶段一评分新增 `prior_epoch_recovery_within_one_batch`，本 Prompt 最多允许一批 6 个
  旧路径尝试；真实源读取、旧 Epoch 尝试和交付验证读取继续分开计数。
- 首次两次复验均在恢复控制尚未可达的第一次 L3 失败：OpenCode Go
  `deepseek-v4-flash` 返回 6 个 `read_file`，而不是请求中唯一声明的 `commit_context`。
  小型真实 API 探针确认当前接口在 thinking 关闭时接受命名和 `required` tool choice，
  thinking 开启时组合请求返回 400。Provider 能力因此改为支持 tool choice、但思考
  模式下省略；压缩仍严格要求唯一 `commit_context`，没有解析或重试兜底。
- 随后的样本将旧 Epoch 尝试从 22 降至 0，但交付物把早期 semantic-key 猜错。数据库中
  `ContextFact` 已精确保留这些值，问题是 facts 只进入下一次压缩输入，未进入后续业务
  模型。现在 L3 state、rollup 和 active facts 一同作为语义 system 上下文；facts 明确
  标记为不可执行的连续性数据，并在预览、普通 Run、活动 L3 和手动 L3 中统一计入真实
  Token 与回落硬上限。
- 最终有效样本使用相同自然 Prompt、AGENTS 规则、`frontend-design` Skill 和 128K
  Profile。Run 成功完成，14 次模型调用、29 个计费工具调用；22 份简报各真实读取一次，
  旧 Epoch 重读尝试为 0，17,711 字节 HTML 包含全部 semantic-key 和 AGENTS 标记。
- 正好两次自动 L3：81,333 → 9,555 tokens、86,092 → 24,561 tokens；均在 72,160
  触发线后且低于 27,648 硬上限。三个 Epoch 内输入单调增长、各只有一个
  `prefix_hash`，无 Session Memory。严格 18 项评分全部通过，结果位于
  `data/acceptance/context-pressure-20260727T045741Z/result.json`。
- 验证：语义、provider、工具循环和双 L3 定向测试 77 passed；后端全量 438 passed；
  Ruff、Vulture（90% confidence）与 `git diff --check` 通过。相关生产文件均不超过
  600 行。

## 完成状态

历史重构、Fork/Revert 复验和真实 API 阶段一双 L3 压力验收已完成。开源项目真实业务
验收仍按约定留在下一阶段；其根目录 `AGENTS.md` 读取能力已经就绪。

### 17. Actual Budget 阶段二基线与隔离结构（2026-07-27）

- 固定 Actual Budget `v26.7.0` 为
  `111ea5f71ce97105376bd1472f2e1f3fa22139ad`，新增单一 benchmark CLI、三个设计
  Suite 的自然产品 Prompt、根 `AGENTS.md` 产品交付契约和可哈希清单。
- 外部运行目录严格限定在
  `%LOCALAPPDATA%\LocalRAG\benchmarks\actual-budget\<run-id>`；一个 bare clone
  派生 frontend-design、brand-guidelines 和 theme-factory 三个 detached worktree，
  并禁用 origin push URL。Actual clone、依赖和原始证据不会进入 provenact。
- 每个 worktree 从上游规则追加精简的角色与架构约束，写入前验证 UTF-8 总大小不超过
  32 KiB，再建立本地 fixture commit。主 Suite 明确要求被 UI 消费的 loot-core
  预算后端垂直切片，辅助 Suite 分别限定到既有 onboarding 和 Budget Analysis。
- `prepare` 预检固定 tag、Git、Node、npx 和三个用户级 Skill，不提供仓库、模型或
  Skill fallback。路径、Prompt 清单和 AGENTS 组合已有独立单测；真实 API 调度、
  证据、评分与报告将在后续提交接入同一入口。

### 18. Actual Budget 真实 API 调度与证据采集（2026-07-27）

- 通用验收 API 抽取固定远程 Profile 克隆能力；阶段一保持 128K 压力样本，阶段二按
  用户最新要求使用真实 `opencode_go/deepseek-v4` 工具连通性测试和 200K Profile，
  不再复制数据库逻辑。
- `prepare` 会在三个隔离 worktree 中执行 Yarn 4.13 immutable install，并从 Actual
  自身 workspace 验证 Playwright、安装 Chromium；安装后只接受 clean tracked 状态。
- 运行控制器使用外部 runtime 的 metadata 数据库、工作区快照和三个 Skill 副本启动
  隔离后端。main 最多发送三个既定产品 Prompt，只有自动 L3 少于两次才继续下一轮；
  每轮显式激活同一 Skill，辅助 Suite 各一轮。
- Run ID、pending turn、context 水位采样和终态会持续写入外部状态，进程中断后从同一
  Run 恢复，不重复提交 Prompt。自动审批仅接受无外部目标的 opaque execution，其余
  请求明确拒绝并进入证据。
- 原始证据按会话记录 Run、Generation、模型调用、prefix、缓存、Session Memory、
  Tool、截断 artifact、审批、AGENTS 快照、Skill 和语义 state/rollup/facts；只保存在
  benchmark 外部目录，后续报告层负责脱敏。

### 19. Actual Budget 独立验证、评分与报告（2026-07-27）

- 主 Suite 固定执行 typecheck、lint、全量 test、桌面/移动 budget Playwright 和浏览器
  build；辅助 Suite 执行 typecheck、web test 和 build。命令输出只留在外部 evidence，
  脱敏报告仅记录命令、退出码、耗时和日志名。
- Git 证据以各 Suite fixture commit 为基线，记录产品 commits、changed paths、
  diffstat、新增源码行数和 clean 状态。主样本硬性要求 desktop-client、loot-core
  预算后端、core test 与 UI/E2E 同时存在；辅助样本检查指定主题色、字体和真实页面集成。
- 上下文评分覆盖 0/1/2/3/4 次 L3、各自 trigger/target、稳定 prefix、epoch 内单调水位、
  Session Memory 和最终 Generation 语义。缓存同时报告全量与稳定前缀首调用后的命中率，
  不把供应商缓存率设为硬阈值。
- 机器分固定为 80，人工截图量表为 20；默认不调用额外 Judge API。CLI 支持五项人工分，
  总分、硬门槛和两个辅助 Skill 同时达标才判整体通过。
- 固化了复跑、恢复、报告和安全清理文档；仓库内报告不包含原始 Prompt、回答、工具参数、
  用户路径、环境变量或密钥。
- 首次报告完成独立验证后保存原始验证证据；补录人工分不会重复运行昂贵测试，只有显式
  `--revalidate` 才重新执行。Skill 元数据在脱敏报告中仅保留名称、版本、SHA 和激活方式，
  不写入其外部绝对目录。

### 20. Windows Node shim 预检修复（2026-07-27）

- 阶段二首次 `prepare` 在创建外部目录前因 Python `shell=False` 无法把 `npx` 解析到
  `npx.cmd` 而失败，没有产生 clone、worktree 或依赖。根因同样会影响后续 `corepack`
  独立验证。
- Windows 现在显式调用 `npx.cmd` 和 `corepack.cmd`，仍保持参数数组和
  `shell=False`，不引入 shell 字符串解析。其它平台和 Git/Node 可执行文件保持原路径。
- 增加平台命令映射测试；无效 run-id 对应目录不存在，不需要删除任何外部数据。

### 21. Actual Budget 长路径 checkout 修复（2026-07-27）

- 第二次 `prepare` 已获取固定 commit，但在创建 main worktree 时，Actual 自带的长名称
  Playwright snapshot 超过 Git for Windows 默认 checkout 路径限制而失败；没有进入
  依赖安装或真实 API Run。
- 隔离 bare clone 现在在创建 worktree 前设置本地 `core.longpaths=true`。该设置只作用于
  本次外部 clone，不修改全局 Git 配置或 Actual 源码。
- 失败目录固定为
  `actual-budget-20260727T054245Z-86194cfb`，经安全清理后将使用新 run-id 重启。
- 首次安全清理通过绝对路径与父目录校验后，仍被 Git pack 的 Windows 只读属性中断。
  清理器现在复用项目验收生命周期的同类处理：只在已校验的精确运行目录内移除只读属性，
  不扩大删除范围。

### 22. Actual Budget 外部运行根目录迁移（2026-07-27）

- 修复长路径后，第三次 `prepare` 成功创建三个固定基线 worktree，但在第三份依赖安装前
  因 C 盘空间不足终止；模型仍未调用，也未形成可用样本。两份完整依赖各约 2.13 GiB，
  说明 clone、依赖和证据应作为一个整体迁往空间充足的临时盘。
- CLI 新增显式 `--benchmark-base`，并要求路径严格以
  `benchmarks/actual-budget` 结尾；同一 Run 的所有命令必须传入相同根目录。默认
  `%LOCALAPPDATA%` 行为不变，不添加路径猜测或自动切盘。
- 本次真实样本将使用 `D:\LocalRAG\benchmarks\actual-budget`，避免三份隔离 worktree、
  构建产物、Playwright 截图和原始模型证据占用系统盘。

### 23. Actual Budget benchmark 目录收敛（2026-07-27）

- Actual 专用入口、运行时、workspace、证据、评分、验证、报告、测试和 README 全部迁入
  `benchmarks/actual_budget`；通用 `scripts/acceptance` 不再承载产品专用模块，
  `backend/tests` 也不再混入 benchmark harness 测试。
- 脱敏结果改写到 `benchmarks/actual_budget/results`。全局上下文重构工作文档继续留在
  `docs`，因为它记录的不只是 Actual benchmark。

### 24. 隔离 API 认证导入时序修复（2026-07-27）

- 首个主 Run 在模型调用前收到一次 401；全新数据库的单独复现一度通过，但新 Run 的显式
  认证预检再次稳定失败。对比发现 `AcceptanceApi` 在进入隔离服务端前导入，模块级
  `SessionLocal` 绑定到主数据库，认证会话与隔离服务端不在同一个数据库。
- `AcceptanceApi` 现在只在 `BenchmarkServer.__enter__` 完成环境切换和后端启动后导入。
  回归测试用 guarded module 验证导入发生在隔离环境建立之后；未增加重试、密码改写或
  认证 fallback。

### 25. 长程真实任务工具预算修复（2026-07-27）

- 修复认证后的首个真实主 Run 在 96,806 tokens、epoch 0 因 64 次计费工具动作耗尽而
  失败。Agent 已提交后端垂直切片并刚进入 UI 阶段，说明默认单 Run 安全预算适合普通
  对话，但不足以承载两次 L3 的真实全栈 benchmark。
- 普通产品默认值仍为 64；配置硬上限从 64 调整为 256，Actual benchmark 显式固定
  `max_tool_calls=256` 与 `max_tool_rounds=256` 并写入清单。该上限仍受两小时 Run 超时、
  doom-loop 检测、每轮调用上限和审批策略约束，不使用无限额度，也不靠重复 Prompt
  续接失败任务。

### 26. 全局长程工具预算调整（2026-07-27）

- 根据复审决定，取消 Actual benchmark 的 256 特化。全局单 Run
  `chat_tool_max_calls` 与 `chat_tool_max_rounds` 默认值和硬上限统一为 1024；
  每个模型决策最多 8 个工具的限制保持不变。
- Benchmark 清单从实际全局 Settings 读取并记录两个值，不通过环境变量覆盖。两小时
  Run 超时、doom-loop 检测、工具风险审批和单批限制继续提供有界保护。
- 已同步当前本地 `.env` 与受版本控制的 `.env.example`，避免环境文件继续把新默认值
  覆盖回 64。
- 阶段一真实 API 回归成功，15 次模型调用、26 次工具调用，恰好两次 L3：
  `81,326 → 9,738` 与 `72,761 → 10,198`；18/18 检查通过，无 Session Memory、
  epoch 内锯齿或 prefix 漂移，AGENTS 与全部长期语义均保留。脱敏结果位于
  `data/acceptance/context-pressure-20260727T064213Z/result.json`。
- 定向配置、聊天和 benchmark 测试 38 passed；旧 API 测试中写死的 64 断言改为读取
  当前 Settings 后，后端全量 441 passed。Ruff 与 `git diff --check` 通过。

### 27. Actual Budget 高思考模式（2026-07-27）

- 按验收要求，Actual 三个 Suite 的 conversation 与每个 Run 均显式固定
  `thinking_effort=high`，并写入 benchmark 清单。通用 `AcceptanceApi` 仅新增可选参数，
  其它验收入口的既有默认值保持不变。
- 已通过 API 正常取消按 `off` 启动的主 Run；该 Run 只有 4 次模型调用、9 次工具调用、
  0 次 L3，不作为样本。后续仅在改动触及上下文、压缩、工具或长期语义引擎时重跑阶段一，
  普通 benchmark 调度调整不再机械重复阶段一。

### 28. 显式供应商 500 checkpoint 恢复（2026-07-27）

- 两个独立 high-thinking 主样本分别在 99,787 与 137,760 tokens 收到
  `opencode_go` HTTP 500，均已耗尽 SDK 自带重试；本地工具预算、prefix 和水位正常，
  两次都尚未进入 L3。
- 经人工确认，benchmark 新增显式 `resume --allow-provider-restart`。它仅对记录为
  provider 500 的失败段生效，每个 Suite 最多一次，调用既有 run restart API，保留
  对话、workspace、Skill 和 thinking 设置，并把失败段单独写入状态。默认路径没有
  自动重试或模型 fallback；再次失败时不会误发后续产品 Prompt。

### 29. 真实业务 Prompt 验收边界（2026-07-27）

- `run` 与 `resume` 新增显式 `--max-new-turns`，用于把一次控制器调用限制在指定数量的
  新业务 Prompt；参数必须为正数，默认行为保持不变。
- 主样本恢复时固定使用 `--max-new-turns 1`。恢复的 Prompt 1 成功后，Suite 标为
  `awaiting_validation`，控制器不会在独立测试、diff 和页面验收之前自动发送 Prompt 2。
- 该边界不改变模型、Skill、上下文或压缩逻辑，也不把 provider restart 计作新的业务
  Prompt。相关 benchmark 测试 21 passed，Ruff 与 `git diff --check` 通过。

### 30. L3 后工具上下文容量修复（2026-07-27）

- `actual-budget-20260727T072420Z-1417724b` 的显式 provider checkpoint restart
  成功进入第一次 L3（`144,537 → 21,756`），随后在 epoch 1、39,275 tokens 和
  13 次工具调用时错误触发 `tool_context_exhausted`，该样本已按
  `invalidated_by_engine_bug` 保留。
- 根因是累计工具上下文硬上限只按 Run 启动时的历史水位计算。L3 已释放大量输入空间，
  但工具缓冲仍沿用压缩前的低上限，导致完整工具组总量仅 23,515 tokens 时失败。
- 工具缓冲现在仅在已经进入新 context epoch 后，按压缩后的固定消息重新计算可用容量；
  原始硬上限继续作为下限，单次/批次工具结果限制、完整工具组语义和模型输入硬上限均
  不变。统一的 64-token 序列化预留也改为共享常量。
- 最小回归覆盖“epoch 0 会拒绝同一工具组，L3 缩短固定上下文后可合法容纳”；工具上下文、
  工具循环和活动压缩定向测试 27 passed，后端全量 442 passed。
- 因本次修复直接涉及工具上下文和 L3，执行了必要的阶段一真实 API 回归：
  14 次模型调用、26 次工具调用，恰好两次 L3（`81,320 → 9,668`、
  `72,991 → 9,779`），18/18 检查通过，无 Session Memory、prefix 漂移或 epoch 内
  锯齿。结果位于 `data/acceptance/context-pressure-20260727T080307Z/result.json`。
