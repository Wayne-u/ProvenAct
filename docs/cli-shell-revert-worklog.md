# CLI Shell、上下文与回滚改造工作记录

## 目标与不变量

- `!` 进入用户主动 Shell 模式；命令直接执行、实时输出，不走模型工具审批，也不自动请求模型答复。
- 用户命令与稳定输出投影写入会话历史，完整输出保存在 Artifact；下一次模型请求可见，且不回写或重排既有静态前缀。
- `/compact` 只通过现有 L3 Generation 引擎压缩，不在 CLI 侧制造摘要或改写历史。
- `/context` 使用权威预算数据，并在不同终端宽度下保持列和进度条对齐。
- `/revert` 先展示可视化检查点，再进入三种回滚方式的二级选择页；全程支持方向键、Enter 和 Esc。
- CLI 按职责拆分，非必要生产文件不超过 600 行；不增加兜底分支和重复状态机。

## 提交与质量流程

每个阶段依次执行：实现、代码审查、删除冗余、定向测试、静态检查、
`git diff --check`、更新本文档、独立提交。最终在真实 Windows Terminal 中完成全场景验收。

## 已确认的产品语义

- 参考 OpenCode 与 Claude Code 的共同做法：用户手动 Shell 的命令和结果进入后续上下文。
- 采用 Claude Code 可配置行为中的保守默认：Shell 完成后停留在输入态，不自动消耗模型额度。
- “无限制”指不套用 Agent Shell 的权限策略、审批与执行超时；命令仍绑定当前启动目录并保留可审计记录。

## 已完成

### 0. 基线与边界审计

- 确认 CLI 基线：14 个测试文件、65 项测试通过；TypeScript、ESLint、Knip 全部通过。
- 确认现有上下文约束：同一 Generation 内模型消息追加式增长，只有 L3 `/compact` 可降低水位。
- 确认现有 Shell 基础设施已具备实时 stdout/stderr、完整日志 Artifact 和稳定结果投影；本轮新增用户主动入口与持久化运行类型，不复制执行器。
- 识别结构热点：`App.tsx` 同时承担导航、命令、运行和输入上下文状态；`launch.tsx` 同时承担启动、控制器与 Ink 挂载，需要先拆分再扩展。

## 进行中

### 4. 全量回归、冗余审查与真实终端验收

- 待完成。

## 本轮新增完成项

### 3. 可视化 `/revert` 检查点与二级回滚选择

- 新增会话检查点列表 API；`/revert` 不再从已渲染的 Assistant 文本猜测 Run，而只显示
  当前活动分支上已落盘的终态 `RunCheckpoint`。
- 打开 `/revert` 时若当前 Head 已终态但检查点仍在创建，会先完成一次权威检查点捕获，
  消除回答刚结束就打开回滚页面时的竞态。
- 一级页面改为 Rewind 时间线：展示用户当时的问题、时间、成功/失败/取消状态、
  Agent 文件变更数、运行来源、Context Generation 与 current 标记；长问题单行截断。
- 一级页面支持方向键循环选择、Enter 进入二级页、Esc 取消；`/revert <run-id>` 可直接
  定位到指定检查点的二级页。
- 二级页面展示所选问题、该 Run 的路径摘要和三种明确选项：恢复代码与会话、仅恢复
  会话、仅恢复代码；默认选择完整恢复，Esc 返回时间线而不是直接退出。
- 明确提示仅代码模式只处理 Agent 审计到的源码补丁，不会处理手动 Shell 或外部编辑；
  完整恢复继续使用现有工作区快照，三种后端语义没有在 CLI 重复实现。
- 审查：删除原先用于 `/revert` 的 Assistant 摘要猜测路径，保留该轻量函数只供 `/fork`
  默认目标使用；生产文件分别为 `App.tsx` 562 行、`RunActionPrompt.tsx` 115 行、
  `workspace_changes.py` 454 行。
- 验证：新增 API、真实手动 Shell 检查点、双检查点方向键和二级三选项测试；后端回滚
  专项与 CLI 全量测试通过，Ruff、TypeScript、ESLint、Knip、`git diff --check` 通过。

### 2. 用户主动 Shell 运行与上下文持久化

- 新增 `manual_shell` 运行类型和 `/conversations/{id}/shell` 端点；它复用会话唯一活动
  Run、SSE、进程树取消、ToolExecution、Artifact 和终态检查点，不调用模型。
- `!` 可单独进入 Shell 输入态，也支持直接输入 `!<command>`；Shell 状态栏明确显示
  PowerShell 与 `Unrestricted`，Esc 返回对话，命令完成后默认停留在 Shell 模式。
- 用户命令不经过 Agent Shell 的 AST 权限计划、审批、沙箱或执行超时；工作目录固定为
  CLI 启动项目根目录，继承用户环境，Ctrl+C 仍通过统一 Run 取消并终止进程树。
- stdout/stderr 以 250ms 节流写入实时事件；完整交错日志写入 Artifact，终端最终展示
  限制为 32K 字符以避免单行巨量输出拖垮 Ink。
- 下一轮模型上下文获得结构完整的 `assistant tool_call → tool result → assistant` 轮次；
  首次结果投影固定为最多 12K tokens，超出内容通过 `read_tool_output` 继续读取，结果标记
  `trust=untrusted`。
- 手动 Shell 只追加新的消息与工具组，不改变现有 Generation 的稳定前缀；专门测试校验
  `stable_prefix_hash` 保持不变、`model_calls == 0`、无审批事件且完整 Artifact 可用。
- 失败退出码作为已完成的用户命令记录，不自动触发模型；服务中断或 Ctrl+C 则进入统一
  failed/canceled 生命周期，避免自动重放可能已有副作用的命令。
- 顺手修复 Shell 状态栏虽然参与宽度分配却仍渲染模型名的变量误用，并把普通运行与
  Shell 完成后的上下文状态同步收敛为同一函数。
- 验证：后端 49 项 Shell、会话、历史、迁移、重启、监督器与 Artifact 定向测试通过；
  CLI 14 个测试文件、67 项测试通过；Ruff、TypeScript、ESLint、Knip、
  `git diff --check` 通过。

### 1. CLI 模块拆分与 `/compact`、`/context` 校正

- 将 UI 契约、输入上下文状态和启动上下文加载分别拆到 `AppContracts.ts`、
  `useComposerScope.ts` 与 `launchContext.ts`；`App.tsx` 从 582 行降到 487 行，
  `launch.tsx` 从 464 行降到 391 行，行为保持不变。
- 核对 `/compact`：CLI 仍只调用后端强制 L3 压缩端点，并正确区分 `compacted` 与
  无可压缩内容，不在本地改写消息。
- 修复 `/context` 将 API 百分数再次乘以 100 的错误；补充 L3 回落目标展示。
- 用 Ink 列宽布局替换中文字符串 `padEnd`，进度条随终端宽度在 8–28 格之间变化，
  数值列不再因中英文显示宽度不同而错位。
- 审查：没有新增兼容兜底或重复状态；新模块分别为 75、60、92 行。
- 验证：14 个测试文件、65 项测试通过；TypeScript、ESLint、Knip、
  `git diff --check` 通过。

## 待完成

- 全量回归、冗余审查与真实终端验收。
