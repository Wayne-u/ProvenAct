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

## 后续阶段

1. 分代上下文数据核心。
2. 稳定前缀、多级压缩与缓存指标。
3. 检查点、三种回滚与 Fork。
4. 代码修改卡和极简上下文浮层。
5. 双远程模型真实长业务验收。
