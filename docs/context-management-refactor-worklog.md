# 上下文管理重构工作记录

## 目标与不变量

- 同一 `ContextGeneration` 内，模型可见消息只追加、不回写；工具 Schema 保持固定。
- 只有 L3 Generation 压缩可以降低模型可见上下文水位。
- 大型工具结果第一次进入模型前即确定稳定投影，完整内容写入可校验 Artifact。
- 自动 L3 使用输入预算 90% 触发、35% 回落目标，并支持同一 Run 内继续执行。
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

## 待完成

1. 统一 L3 Generation 压缩引擎与 90%/35% 水位。
2. 同一 Run 主动 L3 epoch，移除 L1 尾部压缩。
3. 移除周期 Session Memory/Handoff 与 receipt。
4. 权威上下文 API 与前端展示。
5. 同一 Run 两次自动 L3 的长业务端到端验收。
6. 最终结构、冗余、测试与文档审计。
