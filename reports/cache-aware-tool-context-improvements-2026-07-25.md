# 工具上下文与缓存机制改进记录

## 目标与决策

- 主 Agent 稳态缓存命中率目标不低于 95%。
- UI 仅展示主 Agent 的缓存命中率；所有模型调用总量继续保留用于兼容和诊断。
- Session Memory 继续使用当前模型，但降低触发频率。
- 工具上下文按实际上下文压力压缩，不再按固定调用次数裁剪。

## 步骤 1：主 Agent 缓存指标与诊断

提交标题：`feat: report main-agent cache efficiency`

完成内容：

- 上下文预算 API 增加主 Agent 输入和缓存输入 token 字段。
- UI 的缓存命中率改为仅使用 `tool_decision` 调用。
- 缓存断点只和相同 provider、model、purpose 的前一次调用比较。
- 稳定前缀哈希忽略首条静态系统指令之后的动态状态、Handoff 和收尾指令。

删除内容：

- 删除 UI 使用所有辅助模型调用总量计算缓存率的逻辑。
- 删除跨 purpose 比较缓存前缀的诊断逻辑。

验证结果：

- 后端定向测试：13 项通过。
- 前端定向测试：10 项通过。
- Ruff、Ruff format check、Vulture、ESLint、Knip 和 `git diff --check` 通过。
- 前端生产构建通过；仅保留项目原有的大 chunk 提示。
