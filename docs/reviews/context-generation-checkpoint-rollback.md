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

## 后续阶段

1. 稳定前缀、多级压缩、私有 Artifact 与缓存指标。
2. 检查点、三种回滚与 Fork。
3. 代码修改卡和极简上下文浮层。
4. 双远程模型真实长业务验收。
