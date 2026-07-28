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
