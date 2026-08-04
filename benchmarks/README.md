# ProvenAct Benchmarks

该工程运行两组确定性评测：

- **Harness-Bench**：复用上游任务、fixtures、hooks 和程序化 oracle。
- **Skill-Harness**：10 项确定性 Skill 回归，覆盖激活屏障、真实 Windows 路径、
  附属脚本、引用文件、重复读取收据、精确编辑、中文保持、资源缺失、项目安装
  和多 Skill 选择。

两组评测都通过 ProvenAct 的项目、会话、工具和工作区闭环执行，不使用 LLM 裁判。

仓库另带 `provenact-001-followup-steering` 真实工程任务。模型需要修复一个订单
对账模块；Harness 会根据运行轨迹动态补充生产约束、附件和发布审查请求，并验证
长 Shell 等待、单槽排队/引导、撤回编辑、顺序续跑、配置快照与静态前缀稳定性。
长任务期间模型还必须继续完成不冲突的源码工作，并由 Run 边界主动接收任务终态，
不能依赖重复轮询。业务结果由隐藏用例评分，发布报告由后续排队的 LLM Run 完成，
不采信模型自述。

`provenact-002-selective-task-observation` 要求模型修复多租户结算模块并运行会持续输出
分区进度的生产回放。题面只描述业务结果；Harness 从真实工具轨迹判断模型是否抑制
低价值增量、在需要时选择一次观察或等待、接收终态，并保持 Run 内固定前缀稳定。

## 目录

所有评测内容都在 `D:\my-rag\benchmarks`：

- `.sources\harness-bench`：固定 commit 的上游源码
- `skill_harness\tasks`：本地 Skill 回归任务及程序化 oracle
- `.cache`：pip 与临时文件
- `results`：任务工作区、原始证据与报告

## 准备与检查

```powershell
.\benchmarks\run.ps1 -Action setup
.\benchmarks\run.ps1 -Action profiles
.\benchmarks\run.ps1 -Action preflight -Suite harness_core
.\benchmarks\run.ps1 -Action preflight -Suite skill_harness
```

## 选择任务

直接编辑 `config.json` 最方便：

- `thinking_effort`：`off/low/medium/high/xhigh/max`
- `harness_bench.task_ids`：`"all"` 或任务 ID 数组
- `harness_bench.exclude_task_ids`：排除任务
- `harness_bench.tags`：按任一官方 tag 过滤
- `harness_bench.max_cases`：限制用例数
- `skill_harness.task_ids`：`"all"` 或 Skill 回归任务 ID 数组
- `skill_harness.tags`、`max_cases`：按标签选择或限制数量

也可以临时使用 PowerShell 参数覆盖：

```powershell
.\benchmarks\run.ps1 `
  -Action plan `
  -Suite custom `
  -HarnessTags file `
  -HarnessMaxCases 3
```

## 运行和断点续跑

```powershell
.\benchmarks\run.ps1 `
  -Action run `
  -Suite harness_core `
  -ProfileId "<被测模型配置 ID>"
```

命令开始时会打印 `RUN_ID`。中断后使用相同 ID 恢复，已完成用例不会重跑：

```powershell
.\benchmarks\run.ps1 `
  -Action run `
  -Suite harness_core `
  -ProfileId "<被测模型配置 ID>" `
  -RunId "<原 RUN_ID>"
```

最终产物位于 `results\<RUN_ID>\summary.md` 和 `summary.json`。

单独运行全部 Skill-Harness：

```powershell
.\benchmarks\run.ps1 `
  -Action run `
  -Suite skill_harness `
  -ProfileId "<被测模型配置 ID>"
```

`formal` 和 `harness_core` 会在 Harness-Bench 后继续运行全部 10 项
Skill-Harness；使用同一 Run ID 时两组都支持逐项断点续跑。
任务集合或统计口径变化会改变 `selection_hash`；这时必须创建新 Run ID，
不能把旧结果与新用例混合续跑。

只运行指定 Skill 用例：

```powershell
.\benchmarks\run.ps1 `
  -Action run `
  -Suite skill_harness `
  -ProfileId "<被测模型配置 ID>" `
  -SkillTaskIds skill-001-auto-script,skill-003-chinese-language
```

## 分数边界

报告使用 Harness-Bench 官方程序化 `outcome_score`，不伪造上游代理日志中的
process score。它适合衡量 ProvenAct harness 在真实工具、工作区、长任务和
错误恢复场景下的结果质量。

Skill-Harness 的每个检查都来自运行状态、工具轨迹或工作区产物，不把模型的自述
当作成功证据。`deferred`、`command_nonzero` 和 `file_unchanged` 分别统计，
不会混入工具协议错误。
