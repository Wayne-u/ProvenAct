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
